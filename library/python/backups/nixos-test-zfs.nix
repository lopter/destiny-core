# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The ZFS data-plane VM test (`checks.zfs-dump-restore`, spec AR-2§7.4). It imports
# the shared bring-up (nixos-test-common.nix) and supplies only the three seams:
# the ZFS storage overlay, the zfs jobs, and the matrix/negative/resume script.
# The OpenBao + SSH-CA + role/AppRole/policy + TrustedUserCAKeys + ExposeAuthInfo
# bring-up is IDENTICAL to the rsync test — proving the locked-down trust model
# carries the ZFS backend with no provisioning delta (AR-2§6, AR-2§7.4).
#
# Because the dump/restore CLI exits 0 even when a job fails (the orchestrator
# emails FAILED and continues), the DATA assertions (content + matching GUID) are
# the matrix assertions; the `strategy=...` log line pins HOW the data moved.
{
  pkgs,
  backups,
}:
{
  inherit pkgs backups;

  name = "zfs-dump-restore";

  # --- seam 1: storage overlay (per-node so each gets a DISTINCT hostId; two
  # ZFS hosts sharing a hostId trips ZFS multihost/MMP protection). The file vdev
  # keeps the test self-contained; it is created in an early subtest below.
  siteModule = nodeName: {
    boot.supportedFilesystems = [ "zfs" ];
    networking.hostId = if nodeName == "siteA" then "deadbeef" else "feedface";
    environment.systemPackages = [ pkgs.zfs ];
  };

  # --- seam 2: the zfs jobs (mirror the rsync pair) + one rsync job whose
  # endpoint lives on a ZFS dataset (the AR-2§7.4.4 cross-backend is_mounted case).
  # localPath/remotePath are DATASET names for zfs jobs, filesystem paths for the
  # rsync job.
  jobs = {
    push-a-to-b = {
      type = "zfs";
      direction = "push";
      localHost = "siteA";
      localPath = "tank/source";
      remoteHost = "siteB";
      remotePath = "tank/backup-from-a";
      zfsRetention = {
        keepLast = 3;
        keepDaily = 7;
        keepWeekly = 4;
      };
    };
    pull-a-to-b = {
      type = "zfs";
      direction = "pull"; # warns at eval/validate time (restore-pull unsupported)
      localHost = "siteB";
      localPath = "tank/backup-pull-a";
      remoteHost = "siteA";
      remotePath = "tank/source";
      zfsRetention = {
        keepLast = 3;
        keepDaily = 7;
      };
    };
    # AR-2§7.4.4: an rsync job whose remotePath is a plain directory INSIDE a ZFS
    # dataset's mountpoint — the arrangement the fstab-only is_mounted got wrong.
    rsync-on-zfs = {
      type = "rsync";
      direction = "push";
      localHost = "siteA";
      localPath = "/tank/source-rsync/";
      remoteHost = "siteB";
      remotePath = "/tank/rsync-target/inbox";
      oneFileSystem = false;
    };
  };

  testScript = # python
    ''
      import base64

      def guids(node, ds):
          out = node.succeed(f"zfs list -H -p -o guid -t snapshot {ds} 2>/dev/null || true")
          return set(out.split())

      def zfs_marker(job, action, **fields):
          import base64, json
          obj = {"jobName": job, "action": action, **fields}
          body = base64.urlsafe_b64encode(json.dumps(obj).encode()).decode()
          return "clan-destiny-backups-request:" + body

      def issue_cert(node, job):
          return node.succeed(
              f"clan-destiny-backups interactive-issue-cert {job} --out-dir /run"
          ).strip()

      def agent_run(client, server, cert, marker):
          # Send `marker` to `server`'s forced sshd-agent over a legit cert; the
          # marker becomes SSH_ORIGINAL_COMMAND. Returns the (failing) output.
          return client.fail(
              "ssh -o StrictHostKeyChecking=no "
              "-i /etc/ssh/ssh_host_ed25519_key -i " + shlex.quote(cert) + " "
              f"root@{server} " + shlex.quote(marker) + " 2>&1")

      with subtest("[pool] create the test pools"):
          for m in (siteA, siteB):
              m.succeed("truncate -s 2G /pool.img && zpool create -f tank /pool.img")
          siteA.succeed("zfs create tank/source")

      with subtest("[cell 1] dump-push: full send, GUID match, readonly backup"):
          siteA.succeed("echo hello > /tank/source/file && sync")
          out = siteA.succeed("clan-destiny-backups dump --job push-a-to-b 2>&1")
          assert "strategy=full" in out, out
          assert guids(siteA, "tank/source") & guids(siteB, "tank/backup-from-a"), \
              "no matching GUID -> recv did not land"
          # The backup dataset is readonly=on (AR-2§3.6): a POSIX write must fail.
          siteB.succeed("zfs mount tank/backup-from-a")
          assert "hello" in siteB.succeed("cat /tank/backup-from-a/file")
          siteB.fail("touch /tank/backup-from-a/should-fail")
          # The just-received snapshot carries a LOCAL received_at stamp (AR-2§2.7).
          stamp = siteB.succeed(
              "zfs get -H -o value -s local "
              "net.clan-destiny.backups:received_at "
              "$(zfs list -Hp -o name -t snapshot -d 1 tank/backup-from-a | head -1)"
          ).strip()
          assert stamp.isdigit(), f"received_at not stamped: {stamp!r}"
          # INVARIANT (AR-2§2.1, safety #1): the tool stamps received_at ONLY on
          # snapshots, NEVER the dataset — so the backup dataset's own value is
          # unset (a dataset-level value would be inherited by every unstamped
          # snapshot, reopening the forge hole).
          assert siteB.succeed(
              "zfs get -H -o value -s local net.clan-destiny.backups:received_at "
              "tank/backup-from-a").strip() in ("-", "")

      with subtest("[neg] agent recv `-x` strips a stream-borne forged dataset received_at"):
          # A compromised client bypasses the tool and pipes its OWN `zfs send -p`
          # carrying a forged DATASET-level received_at — which, received, would be
          # inherited by every unstamped snapshot and make honest history evictable
          # (AR-2§2.7/AR-2§3.7). The agent recv MUST `-x` strip it so RECEIVED_AT_PROP stays
          # authoritative-by-construction (safety #1). Runs here, right after cell 1
          # (a clean common base), and restores the post-cell-1 state afterward.
          sync1 = siteA.succeed(
              "zfs list -Hp -o name -t snapshot -d 1 tank/source | head -1"
          ).strip().split("@", 1)[1]
          siteA.succeed(
              "zfs set net.clan-destiny.backups:received_at=9999999999 tank/source")
          siteA.succeed("zfs snapshot tank/source@forge")
          cert = issue_cert(siteA, "push-a-to-b")
          siteA.succeed(
              f"zfs send -p -i @{sync1} tank/source@forge | "
              "ssh -o StrictHostKeyChecking=no -i /etc/ssh/ssh_host_ed25519_key -i "
              + shlex.quote(cert) + " root@siteB "
              + shlex.quote(zfs_marker("push-a-to-b", "dump", op="recv")))
          # the backup DATASET must carry NO received_at (stripped by -x).
          val = siteB.succeed(
              "zfs get -H -o value net.clan-destiny.backups:received_at "
              "tank/backup-from-a").strip()
          assert val in ("-", ""), f"forged dataset-level received_at landed: {val!r}"
          # restore the post-cell-1 state so the matrix below is unaffected.
          siteA.succeed("zfs inherit net.clan-destiny.backups:received_at tank/source")
          siteA.succeed("zfs destroy tank/source@forge")
          siteB.succeed("zfs destroy tank/backup-from-a@forge")

      with subtest("[cell 2] dump-pull: server SENDS its latest snapshot to siteB"):
          out = siteB.succeed("clan-destiny-backups dump --job pull-a-to-b 2>&1")
          assert "strategy=full" in out, out
          assert guids(siteA, "tank/source") & guids(siteB, "tank/backup-pull-a"), \
              "no matching GUID -> dump-pull did not land"

      with subtest("[resume] interrupted recv resumes via send -t, not from zero"):
          DS = "tank/backup-pull-a"
          # A large incompressible incremental into the EXISTING dataset (sidesteps
          # the fresh-full BP_IS_HOLE cleanup-destroy, so the partial is durable).
          siteA.succeed(
              "dd if=/dev/urandom of=/tank/source/big bs=1M count=256 conv=fsync "
              "&& zfs snapshot tank/source@big")
          siteB.succeed("echo 1 > /sys/module/zfs/parameters/zfs_txg_timeout")
          siteB.execute(
              "clan-destiny-backups dump --job pull-a-to-b >&2 &", check_return=False)
          # Wait until the resumable state PROVABLY exists, THEN kill — no sleep race.
          siteB.wait_until_succeeds(
              f"test \"$(zfs get -H -o value receive_resume_token {DS})\" != -")
          # The `[z]`/`[c]` bracket trick stops the pattern from matching the
          # very shell running pgrep/pkill (its own argv contains the literal),
          # which would otherwise make `pgrep` ALWAYS find something and hang
          # `wait_until_fails`. Wait for BOTH the receive AND the dump process to
          # die: the dump holds the per-dataset flock (AR-2§2.9), so the re-run would
          # otherwise skip ("already running") instead of resuming.
          siteB.execute("pkill -9 -f '[z]fs receive'", check_return=False)
          siteB.execute("pkill -9 -f '[c]lan-destiny-backups'", check_return=False)
          siteB.wait_until_fails("pgrep -f '[z]fs receive'")
          siteB.wait_until_fails("pgrep -f '[c]lan-destiny-backups'")
          assert siteB.succeed(
              f"zfs get -H -o value receive_resume_token {DS}").strip() not in ("", "-")
          # Re-run: it must RESUME (send -t), not restart — proven by the log line.
          out = siteB.succeed("clan-destiny-backups dump --job pull-a-to-b 2>&1")
          assert "strategy=resume" in out, out
          assert siteB.succeed(
              f"zfs get -H -o value receive_resume_token {DS}").strip() in ("", "-")
          assert guids(siteA, "tank/source") & guids(siteB, DS)

      with subtest("[cell 3] restore-push: replay backup into a fresh live dataset"):
          siteA.succeed("zfs destroy -r tank/source")  # simulate loss
          out = siteA.succeed("clan-destiny-backups restore --job push-a-to-b 2>&1")
          assert "strategy=" in out, out
          assert "hello" in siteA.succeed("cat /tank/source/file")

      # ===================================================================
      # AR-2§7.4.1 negative cases — prove the AR-2§3 boundaries over a legit cert.
      # The agent's _fail exits 1, so the ssh command fails; the error carries the
      # `clan-destiny-backups: {"error"…}` prefix.
      # ===================================================================

      with subtest("[neg] restore-pull refused (client AND agent)"):
          # Client refuses (AR-2§2.8): the CLI exits 0 but logs the refusal.
          out = siteB.succeed(
              "clan-destiny-backups restore --job pull-a-to-b 2>&1")
          assert "restore is not supported for zfs pull jobs" in out, out
          # Agent rejects a hand-built recv with action=restore (AR-2§3.6): the server
          # (siteA) would force-write its live dataset — refused.
          cert = issue_cert(siteB, "pull-a-to-b")
          out = agent_run(siteB, "siteA", cert,
                          zfs_marker("pull-a-to-b", "restore", op="recv"))
          assert 'clan-destiny-backups: {"error"' in out, out
          assert "only permitted for dump" in out, out

      with subtest("[neg] wrong-direction op (flip a receive into an exfil send)"):
          # A `send` op on cell 1 (server siteB is the RECEIVER) is an exfil flip.
          cert = issue_cert(siteA, "push-a-to-b")
          out = agent_run(siteA, "siteB", cert,
                          zfs_marker("push-a-to-b", "dump", op="send", target="x"))
          assert 'clan-destiny-backups: {"error"' in out, out
          assert "server is not the sender" in out, out

      with subtest("[neg] dataset escape (sibling via / or @ or newline in target)"):
          cert = issue_cert(siteA, "push-a-to-b")
          for bad in ("evil/escape", "snap@evil", "snap\n"):
              out = agent_run(siteA, "siteB", cert,
                              zfs_marker("push-a-to-b", "dump", op="send", target=bad))
              assert 'clan-destiny-backups: {"error"' in out, out
          # The legit job still works afterwards (the agent is not wedged).
          siteA.succeed("echo hello2 > /tank/source/file && sync")
          siteA.succeed("clan-destiny-backups dump --job push-a-to-b")

      with subtest("[neg] resume-token escape (unpinned send -t)"):
          # A send carrying a resume token whose embedded dataset is not the pinned
          # one is rejected server-side by assert_resume_token_targets (AR-2§3.6). A
          # syntactically-valid but bogus token is rejected as invalid/stale; the
          # precise unpinned-dataset path is covered by the unit tests.
          cert = issue_cert(siteB, "pull-a-to-b")
          out = agent_run(siteB, "siteA", cert,
                          zfs_marker("pull-a-to-b", "dump", op="send",
                                     resumeToken="1-aaaa-bbbb-cccc"))
          assert 'clan-destiny-backups: {"error"' in out, out

      with subtest("[neg] retention on a hostile cell"):
          # A `retention` op on the PULL job (server is the sender, not the backup
          # owner) is rejected — retention has the broadest destructive authority.
          cert = issue_cert(siteB, "pull-a-to-b")
          out = agent_run(siteB, "siteA", cert,
                          zfs_marker("pull-a-to-b", "dump", op="retention"))
          assert 'clan-destiny-backups: {"error"' in out, out
          assert "retention is only permitted on the dump-push server" in out, out

      # ===================================================================
      # AR-2§7.4.2 GFS retention (count-based, prefix-scoped, keeps the base). The unit
      # tests pin the algorithm; here we prove the server-side `retention` op runs,
      # is prefix-scoped, and keeps the createtxg-newest base.
      # ===================================================================
      with subtest("[retention] server prune is prefix-scoped and keeps the base"):
          # Seed extra tool snapshots (old received_at) + one FOREIGN snapshot on
          # the backup dataset, then trigger the retention op via a hand-built
          # request and assert the foreign + base survive and something was pruned.
          base_ds = "tank/backup-from-a"
          for i in range(8):
              short = f"clan-destiny-backups:siteA:2026010{i + 1}T000000Z"
              siteB.succeed(f"zfs snapshot {base_ds}@{short}")
              # stamp an OLD received_at so GFS can bucket and evict beyond budget.
              epoch = 1704067200 + i * 86400  # 2024-01-01 + i days
              siteB.succeed(
                  f"zfs set net.clan-destiny.backups:received_at={epoch} {base_ds}@{short}")
          siteB.succeed(f"zfs snapshot {base_ds}@sanoid_keepme")  # foreign
          before = siteB.succeed(
              f"zfs list -H -o name -t snapshot -d 1 {base_ds}").splitlines()
          newest = siteB.succeed(
              f"zfs list -Hp -o name -s createtxg -t snapshot -d 1 {base_ds} "
              "| tail -1").strip()
          cert = issue_cert(siteA, "push-a-to-b")
          # retention exits 0 on success (no `_fail`); use execute, not fail.
          siteA.execute(
              "ssh -o StrictHostKeyChecking=no -i /etc/ssh/ssh_host_ed25519_key -i "
              + shlex.quote(cert) + " root@siteB "
              + shlex.quote(zfs_marker("push-a-to-b", "dump", op="retention"))
              + " 2>&1", check_return=False)
          after = siteB.succeed(
              f"zfs list -H -o name -t snapshot -d 1 {base_ds}").splitlines()
          assert f"{base_ds}@sanoid_keepme" in after, "foreign snapshot was pruned!"
          assert newest in after, "the createtxg-newest base was pruned!"
          assert len(after) < len(before), "retention pruned nothing"

      # ===================================================================
      # AR-2§7.4.4 an rsync endpoint on a ZFS dataset (the cross-backend is_mounted).
      # ===================================================================
      with subtest("[rsync-on-zfs] accepted on a mounted dataset"):
          siteB.succeed("zfs create tank/rsync-target")
          siteB.succeed("mkdir -p /tank/rsync-target/inbox")
          siteA.succeed("mkdir -p /tank/source-rsync && echo r1 > /tank/source-rsync/f")
          siteA.succeed("clan-destiny-backups dump --job rsync-on-zfs")
          assert "r1" in siteB.succeed("cat /tank/rsync-target/inbox/f")

      with subtest("[rsync-on-zfs] refused on an unmounted dataset (leak guard)"):
          siteB.succeed("zfs unmount tank/rsync-target")
          # The mountpoint dir now lives on the parent; the corrected is_mounted
          # must report the dataset NOT mounted via `zfs list` vs `findmnt --target`.
          siteB.succeed("mkdir -p /tank/rsync-target/inbox")
          cert = issue_cert(siteA, "rsync-on-zfs")
          marker = "clan-destiny-backups-request:" + base64.urlsafe_b64encode(
              json.dumps({"jobName": "rsync-on-zfs", "action": "dump"},
                         separators=(",", ":")).encode()).decode()
          bad = f"{marker} --server -logDtpr . /tank/rsync-target/inbox"
          out = siteA.fail(
              "ssh -o StrictHostKeyChecking=no -i /etc/ssh/ssh_host_ed25519_key -i "
              + shlex.quote(cert) + " root@siteB " + shlex.quote(bad) + " 2>&1")
          assert "remote_path is not mounted" in out, out
    '';
}
