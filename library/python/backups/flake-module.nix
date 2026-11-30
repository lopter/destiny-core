# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{ ... }:
let
  mkSshTransportTest = import ./nixos-test-common.nix;
in
{
  flake.lib.backups = { inherit mkSshTransportTest; };

  perSystem =
    { config, pkgs, ... }:
    let
      # callPackage wraps the function in makeOverridable, so
      # `backups.override { useZfs = …; }` works — that is the contract the
      # clan-destiny module depends on (AR-2§5.4). The platform-aware default keeps
      # the bare aarch64-darwin package output evaluating (`zfs` is Linux-only);
      # the module refines `useZfs` per Linux host.
      backups = pkgs.callPackage ./package.nix {
        inherit (config.packages) clan-destiny-openbao;
        useZfs = pkgs.stdenv.hostPlatform.isLinux;
      };
    in
    {
      apps.backups.type = "app";
      apps.backups.program = "${backups}/bin/clan-destiny-backups";

      checks = {
        # Two SEPARATE checks (AR-2§7.4/AR-2§7.5): the rsync test is the regression guard
        # proving the RsyncBackupJob -> SshBackupJob refactor changed nothing, and
        # must stay green WITHOUT any ZFS provisioning on its node. The OpenBao +
        # SSH-CA bring-up is shared in source (nixos-test-common.nix).
        rsync-dump-restore =
          import ./nixos-test-rsync.nix {
            inherit pkgs;
            # The AR-2§7.5 regression baseline is a NON-ZFS host (AR-2§5.4): it must use a
            # zfs-free package so the agent's ZFS-aware is_mounted finds no `zfs`
            # binary and degrades to fstab-only (a `zfs` present without a loaded
            # module — as on this node — is a hard error by design, AR-2§3.3).
            backups = backups.override { useZfs = false; };
          }
          |> mkSshTransportTest
          |> pkgs.testers.runNixOSTest;
        zfs-dump-restore =
          import ./nixos-test-zfs.nix { inherit pkgs backups; }
          |> mkSshTransportTest
          |> pkgs.testers.runNixOSTest;
      };

      devShells.backups = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        ++ backups.nativeBuildInputs
        ++ backups.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/backups"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };

      packages.backups = backups;
    };
}
