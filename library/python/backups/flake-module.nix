{ self, ... }:
{
  perSystem =
    { pkgs, lib, ... }:
    let
      mkBackups =
        ps:
        ps.buildPythonPackage {
          pname = "backups";
          version = "0.0.1";
          src = ./.;
          pyproject = true;

          build-system = [ ps.setuptools ];

          dependencies = with ps; [
            click
            hvac
            pydantic
            requests
          ];

          nativeCheckInputs = [
            pkgs.openbao
            pkgs.openssh # sshd, ssh-keygen for the integration tests

            ps.dobles
            ps.pytest
            # ps.types-hvac
            ps.types-requests
          ];

          propagatedBuildInputs = with pkgs; [
            gzip
            restic
            rsync
            util-linux # findmnt
          ];
        };
      pythonPkgs = pkgs.python3Packages;
      backups = mkBackups pythonPkgs;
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
