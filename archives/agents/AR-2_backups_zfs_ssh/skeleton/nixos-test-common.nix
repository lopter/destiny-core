# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# Normative skeleton: nixos-test-common.nix — the SHARED OpenBao + SSH-CA bring-up
# for BOTH backend VM tests (spec §7.4, §7.5).
#
# The bring-up is factored ONCE here and imported by two thin data-plane tests:
#
#     checks.rsync-dump-restore = runNixOSTest (import ./nixos-test-rsync.nix {...});
#     checks.zfs-dump-restore   = runNixOSTest (import ./nixos-test-zfs.nix   {...});
#
# Two checks, not one merged run (§7.5): the rsync test is the regression guard
# proving the RsyncBackupJob -> SshBackupJob refactor (§1.3) changed nothing. It
# must stay INDEPENDENTLY green and must NOT be forced to carry ZFS provisioning
# (boot.supportedFilesystems=["zfs"], the kernel module, a vdev, networking.hostId)
# on its baseline node. So the bring-up is shared in SOURCE (one truth, no drift)
# while the two runs stay separate. An OPTIONAL umbrella `checks.backups-dump-restore`
# may depend on both for a single generic entry point; it must NOT collapse the two
# derivations.
#
# This module is the bring-up of the live rsync test
# (`@destiny-core//library/python/backups/nixos-test.nix:31-259` at 6464929),
# parameterized by three seams the data-plane tests supply:
#   * jobs        : the `clan-destiny.backups.jobsByName` attrset for both sites.
#   * siteModule  : a FUNCTION `nodeName -> NixOS module` merged into each node
#                   (so per-node values like `networking.hostId` differ). `_: {}` for
#                   rsync; the ZFS pool setup + a per-node hostId for zfs (§7.4).
#   * testScript  : the Python matrix + negatives for this backend, appended after
#                   the bring-up in the SAME Python scope. The bring-up exports these
#                   names for the data plane to use (do not shadow them):
#                   `role_id`, `secret_id`, `known_hosts`, `site_config`, `siteA`,
#                   `siteB` (nixos-test.nix:170-259).
#
# Everything below the seams (the CA keypair built at eval, OpenBao init/unseal,
# `config/ca`, the sshd-agent role with allowed_critical_options="none" + empty
# extensions, the AppRole, the ssh-backups-signer policy, TrustedUserCAKeys,
# ExposeAuthInfo, per-site `clan-destiny.backups` config, known_hosts, and the
# ssh-keyscan into /root/.ssh/known_hosts) is IDENTICAL for both backends — which
# is exactly the property §6/§7.4 assert: the ZFS backend rides the same locked-down
# trust model with no provisioning delta.

{ self, pkgs, lib, backups, jobs, siteModule ? (_: { }), testScript }:

{
  name = "backups-ssh-transport-common";  # the data-plane test overrides `name`

  nodes =
    let
      # ---- the shared bring-up (verbatim from nixos-test.nix:31-259) ----------
      # site_config(): per-node clan-destiny.backups + ssh block + CA trust, exactly
      # as the rsync test builds it (nixos-test.nix:31-168). `jobs` is the only knob.
      siteConfig = nodeName: {
        imports = [ (siteModule nodeName) ];  # backend storage overlay (_: {} for rsync)
        clan-destiny.backups = {
          inherit jobs;                     # the data-plane test supplies these
          # … restic/ssh blocks, fqdn=<nodeName>, package = cfg.package, etc. …
        };
        # services.openssh.settings = { ExposeAuthInfo = true; TrustedUserCAKeys = …; };
        # PermitRootLogin assertion, knownHosts pubkey-uniqueness — all UNCHANGED (§5.3).
        environment.systemPackages = [ backups /* + pkgs.rsync OR pkgs.zfs per test */ ];
      };
    in
    {
      siteA = siteConfig "siteA";
      siteB = siteConfig "siteB";
    };

  # The OpenBao + CA + role/AppRole/policy bring-up runs as the first subtests,
  # then the backend's own data-plane script. The bring-up Python is the verbatim
  # nixos-test.nix:170-259 block (CA import into OpenBao, role create with
  # default_critical_options.force-command + allowed_critical_options="none" +
  # empty extensions, AppRole, policy write, ssh-keyscan).
  testScript = ''
    # --- shared bring-up (nixos-test.nix:170-259, verbatim) ---
    # start_all(); openbao init/unseal; import CA; create sshd-agent role; AppRole;
    # policy; deploy role-id/secret-id; ssh-keyscan -H both sites into known_hosts.
    ${"" /* placeholder: the shared bring-up script text */}

    # --- backend data plane (supplied by the importing test) ---
    ${testScript}
  '';
}
