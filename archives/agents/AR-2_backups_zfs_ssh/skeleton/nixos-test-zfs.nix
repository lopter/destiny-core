# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# Normative skeleton: nixos-test-zfs.nix — the ZFS data-plane VM test
# (`checks.zfs-dump-restore`, spec §7.4). It imports the shared bring-up
# (nixos-test-common.nix) and supplies only the three seams: the ZFS storage
# overlay, the zfs jobs, and the matrix/negative/resume test script. The OpenBao +
# SSH-CA + role/AppRole/policy + TrustedUserCAKeys + ExposeAuthInfo bring-up is
# identical to the rsync test — proving the locked-down trust model carries the ZFS
# backend with no provisioning delta (§6, §7.4).

{ self, pkgs, lib, backups }:

import ./nixos-test-common.nix {
  inherit self pkgs lib backups;

  # --- seam 1: storage overlay (a per-node FUNCTION; rsync passes `_: {}`) ---
  # Per-node so each node gets a DISTINCT networking.hostId — two ZFS hosts on one
  # VLAN sharing a hostId trips ZFS multihost (MMP) protection.
  siteModule = nodeName: {
    boot.supportedFilesystems = [ "zfs" ];
    networking.hostId = if nodeName == "siteA" then "deadbeef" else "feedface";
    # A file vdev keeps the test self-contained (no spare virtual disk needed),
    # created in an early subtest below. Size it for the existing small dataset +
    # the largest incremental (the resume subtest dd's 256 MB) + ZFS overhead:
    # 2 GB is adequate for count=256; if you bump the dd `count=`, grow the vdev or
    # the receive ENOSPCs (which would ALSO leave a resume token and mask intent).
    environment.systemPackages = [ pkgs.zfs ];   # backend supplies its own tool
  };

  # --- seam 2: the zfs jobs (mirror the rsync pair) ------------------------
  # localPath / remotePath are DATASET names, not filesystem paths (§4.2, §5.2).
  jobs = {
    push-a-to-b = {                          # cell 1: dump-push  (server RECEIVES)
      type = "zfs"; direction = "push";
      localHost = "siteA"; localPath = "tank/source";
      remoteHost = "siteB"; remotePath = "tank/backup-from-a";
      zfsRetention = { keepLast = 3; keepDaily = 7; keepWeekly = 4; };
    };
    pull-a-to-b = {                          # cells 2/3: dump-pull / restore-push
      type = "zfs"; direction = "pull";      #            (server SENDS)
      localHost = "siteB"; localPath = "tank/backup-pull-a";
      remoteHost = "siteA"; remotePath = "tank/source";
      zfsRetention = { keepLast = 3; keepDaily = 7; };
      # NOTE: a zfs pull job warns at eval/validate time — restore-pull is
      # unsupported (§4.4, §5.2). The job backs up; restore-pull is a negative case.
    };
  };

  # --- seam 3: the data-plane test script ----------------------------------
  # The bring-up runs first (nixos-test-common.nix); this is appended after it.
  testScript = ''
    # ===================================================================
    # §7.4 ZFS matrix. A cell's data only moves if sshd-agent accepted the
    # correct op (send vs recv) for that cell's server_is_sender value (§3.6),
    # so the data/GUID assertions ARE the matrix assertions (nixos-test.nix:20-23).
    # Each served cell also asserts the strategy log line (§2.3: full/incremental/
    # resume), so the matrix pins HOW data moved, not only THAT it did.
    #
    #  # | action  | direction | server op   | server_is_sender | served?
    #  1 | dump    | push      | recv (-s -u)| no               | yes
    #  2 | dump    | pull      | send        | yes              | yes
    #  3 | restore | push      | send        | yes              | yes
    #  4 | restore | pull      | recv        | no               | REFUSED (§2.5.3)
    # ===================================================================

    with subtest("[pool] create the test pools"):
        for m in (siteA, siteB):
            m.succeed("truncate -s 2G /pool.img && zpool create -f tank /pool.img")
        siteA.succeed("zfs create tank/source")

    with subtest("[cell 1] dump-push: seed, dump, assert GUID + content on siteB"):
        siteA.succeed("echo hello > /tank/source/file && sync")
        siteA.succeed("clan-destiny-backups dump --job push-a-to-b")
        # data + a MATCHING guid appear on the destination dataset:
        src = siteA.succeed("zfs list -H -p -o name,guid -t snapshot tank/source")
        dst = siteB.succeed(
            "zfs list -H -p -o name,guid -t snapshot tank/backup-from-a")
        # assert a guid from src is present in dst (GUID match => the recv landed).
        # backup dataset is readonly=on (§3.6): writing through POSIX must fail.
        siteB.fail("echo x > /tank/backup-from-a/file")

    with subtest("[cell 2] dump-pull: server SENDS its latest snapshot to siteB"):
        siteB.succeed("clan-destiny-backups dump --job pull-a-to-b")
        # assert content + GUID on tank/backup-pull-a (siteB-local).

    with subtest("[cell 3] restore-push: replay backup into a fresh live dataset"):
        # restore the push job's backup (tank/backup-from-a on siteB) back to siteA.
        siteA.succeed("zfs destroy -r tank/source")     # simulate loss
        siteA.succeed("clan-destiny-backups restore --job push-a-to-b")
        siteA.succeed("grep hello /tank/source/file")   # data recovered (-s -F local)

    # ===================================================================
    # §7.4.1 negative cases — prove the §3 boundaries, hand-building a marker over a
    # legitimately minted cert (as the rsync test does, nixos-test.nix:278-298).
    # ===================================================================

    with subtest("[neg] restore-pull is refused (client AND agent)"):
        # client refuses (§2.8):
        siteB.fail("clan-destiny-backups restore --job pull-a-to-b")
        # agent rejects a hand-built recv with action=restore (§3.6):
        #   assert the "server receive is only permitted for dump" error + the
        #   `clan-destiny-backups: {"error"…}` prefix.

    with subtest("[neg] history preservation under a hostile recv (no -F exists)"):
        # seed several snapshots on tank/backup-from-a, then hand-build a recv and
        # confirm there is NO way to express -F; a subsequent divergent push fails
        # CLOSED and the pre-existing snapshots survive.
        pass

    with subtest("[neg] wrong-direction op (flip a receive into an exfil send)"):
        # send a `send` request on cell 1 (server is the RECEIVER); assert the
        # direction-gate error (§3.6) + the error prefix.
        pass

    with subtest("[neg] dataset escape (sibling via / or @ in target)"):
        # hand-build a request whose target contains '/' or '@' or a trailing '\n';
        # assert decode/validation rejects it (§3.4/§3.5) and the legit job still
        # works afterwards (the agent is not wedged). Mirrors nixos-test.nix:279-298.
        pass

    with subtest("[neg] resume-token escape (unpinned send -t)"):
        # hand-build a `send` with a resume_token whose embedded dataset is NOT the
        # pinned one; assert assert_resume_token_targets rejects it server-side
        # ("resume token does not reference the pinned dataset", §3.6).
        pass

    with subtest("[neg] retention on a hostile cell"):
        # hand-build a `retention` request on the PULL job (not dump-push) and assert
        # the agent rejects it ("retention is only permitted on the dump-push
        # server", §3.10) — retention has the broadest destructive authority, so it
        # is exercised on a hostile cell here, not only in unit tests (§7.3).
        pass

    # ===================================================================
    # §7.4.2 GFS retention coverage (count-based, no clock — §2.7).
    # ===================================================================
    with subtest("[retention] GFS prune keeps the policy set + the createtxg base"):
        # seed tank/backup-from-a with sync snapshots spanning several days/weeks
        # (set each snapshot's `creation` by snapshotting at controlled times, OR
        # back-date via received `creation`); re-run the push dump (final step is the
        # `retention` op, §2.5.1); assert: snapshots outside the keepDaily/keepWeekly
        # buckets are gone, the createtxg-newest base remains, a FOREIGN
        # (non clan-destiny-backups_*) snapshot is untouched, and — because GFS is
        # count-based — back-dating `creation` does NOT change which survive (the
        # forge-resistance property, §2.7).
        pass

    # ===================================================================
    # §7.4.3 resume coverage — MANDATORY (§7.4.3). Deterministic via pkill + a
    # token-presence POLL (never a fixed sleep), on the dump-pull cell (the
    # receiver is the local client `zfs receive`, so the kill is local and precise).
    # An incremental-into-existing receive sidesteps the fresh-full BP_IS_HOLE
    # cleanup-destroy guard (openzfs dmu_recv.c:2752-2773), so the partial state is
    # always durable. Requires ZfsBackupJob to LOG its chosen strategy (§2.3) so
    # "resumed, not restarted" is grep-able rather than inferred.
    # ===================================================================
    with subtest("[resume] interrupted recv resumes via send -t, not from zero"):
        DS = "tank/backup-pull-a"
        siteB.succeed("clan-destiny-backups dump --job pull-a-to-b")   # creates DS
        siteA.succeed("dd if=/dev/urandom of=/tank/source/big bs=1M count=256 "
                      "conv=fsync && zfs snapshot tank/source@big")
        siteB.succeed("echo 1 > /sys/module/zfs/parameters/zfs_txg_timeout")
        # launch in background; detach stdout so execute() returns:
        siteB.execute("clan-destiny-backups dump --job pull-a-to-b >&2 &",
                      check_return=False)
        # wait until the resumable state PROVABLY exists, THEN kill — no sleep race:
        siteB.wait_until_succeeds(
            f"test \"$(zfs get -H -o value receive_resume_token {DS})\" != -")
        siteB.execute("pkill -9 -f 'zfs receive'", check_return=False)
        siteB.execute("pkill -9 -f clan-destiny-backups", check_return=False)
        siteB.wait_until_fails("pgrep -f 'zfs receive'")
        # token survives the kill (durable resumable state):
        assert siteB.succeed(
            f"zfs get -H -o value receive_resume_token {DS}").strip() not in ("", "-")
        # re-run: must RESUME (send -t) and COMPLETE — assert via the strategy log:
        out = siteB.succeed("clan-destiny-backups dump --job pull-a-to-b 2>&1")
        assert "strategy=resume" in out, out   # the §2.3 strategy log line (exact token)
        # token cleared on clean dmu_recv_end; data present; GUID matches source:
        assert siteB.succeed(
            f"zfs get -H -o value receive_resume_token {DS}").strip() in ("", "-")
  '';
}
