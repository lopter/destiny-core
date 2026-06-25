{ self, ... }:
{
  perSystem =
    { pkgs, lib, ... }:
    let
      # callPackage wraps the function in makeOverridable, so
      # `backups.override { useZfs = …; }` works — that is the contract the
      # clan-destiny module depends on (§5.4). The platform-aware default keeps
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
        rsync-dump-restore = pkgs.testers.runNixOSTest (
          import ./nixos-test.nix {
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
