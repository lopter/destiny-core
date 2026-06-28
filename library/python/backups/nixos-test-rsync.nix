# The rsync data-plane VM test (`checks.rsync-dump-restore`, spec AR-2§7.4/AR-2§7.5): the
# existing rsync test re-expressed as the shared bring-up + the rsync data plane,
# so the bring-up is no longer duplicated. Its observable behaviour is unchanged —
# this is the AR-2§7.5 regression guard proving the RsyncBackupJob -> SshBackupJob
# refactor (AR-2§1.3) changed nothing, and it must stay independently green WITHOUT any
# ZFS provisioning on its node (siteModule = _: {}).
#
# | # | action  | direction | client -> | server is | --sender at server |
# | 1 | dump    | push      | siteA->B  | receiver  | no                 |
# | 2 | dump    | pull      | B<-siteA  | sender    | yes                |
# | 3 | restore | push      | siteA<-B  | sender    | yes                |
# | 4 | restore | pull      | B->siteA  | receiver  | no                 |
#
# A cell's data only moves if sshd-agent accepted the correct --sender for that
# cell (validate_server_command, AR-1§3.7), so the data assertions ARE the matrix
# assertions.
{
  self,
  pkgs,
  lib,
  backups,
}:

import ./nixos-test-common.nix {
  inherit self pkgs lib backups;

  name = "rsync-dump-restore";

  # No storage overlay: rsync uses plain mounts. The rsync tools are propagated by
  # backups, but list rsync explicitly for the client runs and the negative test.
  siteModule = _: {
    environment.systemPackages = [ pkgs.rsync ];
  };

  # One push job owned by siteA, one pull job owned by siteB, each making the
  # *other* host the rsync server. localPath/remotePath are filesystem paths.
  jobs = {
    push-a-to-b = {
      type = "rsync";
      direction = "push";
      localHost = "siteA";
      localPath = "/data/source/";
      remoteHost = "siteB";
      remotePath = "/data/pushed-from-a/";
      oneFileSystem = false;
    };
    pull-a-to-b = {
      type = "rsync";
      direction = "pull";
      localHost = "siteB";
      localPath = "/data/backup-from-a/";
      remoteHost = "siteA";
      remotePath = "/data/source/";
      oneFileSystem = false;
    };
  };

  testScript = ''
      def seed_source(tag):
          siteA.succeed("rm -rf /data/source && mkdir -p /data/source/subdir")
          siteA.succeed(f"echo {tag}-file1   > /data/source/file1.txt")
          siteA.succeed(f"echo {tag}-nested  > /data/source/subdir/nested.txt")

      with subtest("Seed canonical data on siteA"):
          seed_source("v1")
          siteB.succeed("mkdir -p /data/pushed-from-a /data/backup-from-a")

      # ---- The matrix -------------------------------------------------------

      with subtest("[1] dump x push  (server siteB is RECEIVER, no --sender)"):
          siteA.succeed("clan-destiny-backups dump --job push-a-to-b")
          assert "v1-file1" in siteB.succeed("cat /data/pushed-from-a/file1.txt")
          assert "v1-nested" in siteB.succeed("cat /data/pushed-from-a/subdir/nested.txt")

      with subtest("[2] dump x pull  (server siteA is SENDER, --sender)"):
          siteB.succeed("clan-destiny-backups dump --job pull-a-to-b")
          assert "v1-file1" in siteB.succeed("cat /data/backup-from-a/file1.txt")
          assert "v1-nested" in siteB.succeed("cat /data/backup-from-a/subdir/nested.txt")

      with subtest("[3] restore x push  (server siteB is SENDER, --sender)"):
          # Restore siteA's local from siteB's pushed backup (cell #1 output).
          siteA.succeed("echo CORRUPT > /data/source/file1.txt")
          siteA.succeed("clan-destiny-backups restore --job push-a-to-b")
          assert "v1-file1" in siteA.succeed("cat /data/source/file1.txt")
          assert "v1-nested" in siteA.succeed("cat /data/source/subdir/nested.txt")

      with subtest("[4] restore x pull  (server siteA is RECEIVER, no --sender)"):
          # Restore siteA's remote source from siteB's pulled backup (cell #2).
          siteA.succeed("echo CORRUPT2 > /data/source/file1.txt")
          siteB.succeed("clan-destiny-backups restore --job pull-a-to-b")
          assert "v1-file1" in siteA.succeed("cat /data/source/file1.txt")
          assert "v1-nested" in siteA.succeed("cat /data/source/subdir/nested.txt")

      # ---- Negative: sshd-agent rejects an out-of-bounds request ------------
      with subtest("sshd-agent rejects a request whose path escapes remote_path"):
          # Mint a real cert for a legitimate job (also exercises
          # interactive-issue-cert, AR-1§4.5), then hand-build an SSH_ORIGINAL_COMMAND
          # whose trailing path is /etc/ instead of the job's remotePath. The
          # cert's role-forced command runs sshd-agent regardless of what we ask
          # ssh to run, so our string becomes SSH_ORIGINAL_COMMAND and is rejected
          # by validate_server_command (AR-1§3.7 rule 5).
          cert = siteA.succeed(
              "clan-destiny-backups interactive-issue-cert push-a-to-b --out-dir /run").strip()
          marker = "clan-destiny-backups-request:" + base64.urlsafe_b64encode(
              json.dumps({"jobName": "push-a-to-b", "action": "dump"},
                         separators=(",", ":")).encode()).decode()
          bad = f"{marker} --server -logDtpr . /etc/"
          out = siteA.fail(
              "ssh -o StrictHostKeyChecking=no "
              "-i /etc/ssh/ssh_host_ed25519_key -i " + shlex.quote(cert) + " "
              "root@siteB " + shlex.quote(bad) + " 2>&1")
          assert 'clan-destiny-backups: {"error"' in out, out
          # The legitimate paths still work afterwards (server not wedged):
          siteA.succeed("clan-destiny-backups dump --job push-a-to-b")
  '';
}
