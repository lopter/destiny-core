{ self, ... }:
{
  perSystem =
    { pkgs, lib, ... }:
    let
      runtimeTools = with pkgs; [
        gzip
        openssh
        restic
        rsync
        util-linux # findmnt
      ];
      mkBackups =
        ps:
        ps.buildPythonPackage {
          pname = "backups";
          version = "0.0.1";
          src = ./.;
          pyproject = true;

          build-system = [ ps.setuptools ];

          nativeBuildInputs = [ pkgs.makeWrapper ];

          dependencies = with ps; [
            click
            hvac
            pydantic
            requests
          ];

          nativeCheckInputs = runtimeTools ++ [
            pkgs.openbao

            ps.dobles
            ps.pytest
            # ps.types-hvac
            ps.types-requests
          ];

          makeWrapperArgs = [
            "--prefix PATH : ${lib.makeBinPath runtimeTools}"
            # The wrapped script bakes its deps into sys.path via
            # site.addsitedir, so it never needs PYTHONPATH; clear any
            # inherited value so it can't inject/shadow modules at runtime.
            "--unset PYTHONPATH"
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
