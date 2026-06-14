{
  perSystem =
    { pkgs, ... }:
    let
      mkHooks =
        ps:
        ps.buildPythonApplication {
          pname = "qemu-backup-hooks";
          version = "0.0.1";
          src = ./.;
          pyproject = true;

          build-system = [ ps.setuptools ];

          dependencies = [ ps.click ];

          nativeCheckInputs = [
            ps.dobles
            ps.pytest
          ];
        };
      pythonPkgs = pkgs.python3Packages;
      qemu-backup-hooks = mkHooks pythonPkgs;
    in
    {
      packages.qemu-backup-hooks = qemu-backup-hooks;

      devShells.qemu-backup-hooks = pkgs.mkShell {
        propagatedBuildInputs = [
          pythonPkgs.ipython
          pythonPkgs.mypy
          qemu-backup-hooks.nativeBuildInputs
          qemu-backup-hooks.propagatedBuildInputs
        ];

        shellHook = ''
          export GIT_ROOT="$(git rev-parse --show-toplevel)"
          export PKG_ROOT="$GIT_ROOT/library/python/qemu-backup-hooks"
          export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
          export PATH="$PKG_ROOT/bin":"$PATH"
        '';
      };
    };
}
