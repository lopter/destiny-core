{ self, ... }:
{
  perSystem =
    { pkgs, lib, ... }:
    let
      # callPackage wraps the function in makeOverridable, so
      # `backups.override { useZfs = …; }` works — that is the contract the
      # clan-destiny module depends on (AR-2§5.4). The platform-aware default keeps
      # the bare aarch64-darwin package output evaluating (`zfs` is Linux-only);
      # the module refines `useZfs` per Linux host.
      backups = pkgs.callPackage ./package.nix {
        useZfs = pkgs.stdenv.hostPlatform.isLinux;
      };
      pythonPkgs = pkgs.python3Packages;
    in
    {
      apps.backups.type = "app";
      apps.backups.program = "${backups}/bin/clan-destiny-backups";

      checks = {
        # Two SEPARATE checks (AR-2§7.4/AR-2§7.5): the rsync test is the regression guard
        # proving the RsyncBackupJob -> SshBackupJob refactor changed nothing, and
        # must stay green WITHOUT any ZFS provisioning on its node. The OpenBao +
        # SSH-CA bring-up is shared in source (nixos-test-common.nix).
        rsync-dump-restore = pkgs.testers.runNixOSTest (
          import ./nixos-test-rsync.nix {
            inherit
              self
              pkgs
              lib
              ;
            # The AR-2§7.5 regression baseline is a NON-ZFS host (AR-2§5.4): it must use a
            # zfs-free package so the agent's ZFS-aware is_mounted finds no `zfs`
            # binary and degrades to fstab-only (a `zfs` present without a loaded
            # module — as on this node — is a hard error by design, AR-2§3.3).
            backups = backups.override { useZfs = false; };
          }
        );
        zfs-dump-restore = pkgs.testers.runNixOSTest (
          import ./nixos-test-zfs.nix {
            inherit
              self
              pkgs
              lib
              backups
              ;
          }
        );
      };

      devShells.backups = pkgs.mkShell {
        propagatedBuildInputs = [
          pythonPkgs.ipython
          pythonPkgs.mypy

          backups.nativeBuildInputs
          backups.propagatedBuildInputs
        ];

        shellHook = ''
          export GIT_ROOT="$(git rev-parse --show-toplevel)"
          export PKG_ROOT="$GIT_ROOT/library/python/backups"
          # Add current package to PYTHONPATH
          export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"

          # Add clan command to PATH
          export PATH="$PKG_ROOT/bin":"$PATH"
        '';
      };

      packages.backups = backups;
    };
}
