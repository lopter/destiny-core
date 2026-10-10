# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# Normative skeleton: nixos-test-rsync.nix — the rsync data-plane VM test
# (`checks.rsync-dump-restore`, spec §7.4/§7.5). It is the EXISTING rsync test
# (`@destiny-core//library/python/backups/nixos-test.nix` at 6464929) re-expressed
# as the shared bring-up + the rsync data plane, so the bring-up is no longer
# duplicated. Its observable behaviour is unchanged — this is the §7.5 regression
# guard proving the RsyncBackupJob -> SshBackupJob refactor (§1.3) changed nothing,
# and it must stay independently green WITHOUT any ZFS provisioning on its node.

{ self, pkgs, lib, backups }:

import ./nixos-test-common.nix {
  inherit self pkgs lib backups;

  siteModule = _: { };             # no storage overlay: rsync uses plain mounts

  jobs = {
    # the existing rsync push/pull jobs, verbatim from nixos-test.nix:155-168
    # (localPath/remotePath are filesystem paths here, not datasets).
  };

  # the existing rsync matrix + path-escape negative (nixos-test.nix:170-318),
  # moved here unchanged. `name = "rsync-dump-restore"`.
  testScript = ''
    # … verbatim rsync data-plane script (matrix cells + nixos-test.nix:278-298) …
  '';
}
