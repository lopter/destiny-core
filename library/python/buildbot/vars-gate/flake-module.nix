# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      buildbot-vars-gate = pkgs.callPackage ./package.nix { };
    in
    {
      apps.buildbot-vars-gate.type = "app";
      apps.buildbot-vars-gate.program = "${buildbot-vars-gate}/bin/clan-destiny-vars-gate";

      packages.buildbot-vars-gate = buildbot-vars-gate;

      devShells.buildbot-vars-gate = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ buildbot-vars-gate.nativeBuildInputs
        ++ buildbot-vars-gate.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/buildbot/vars-gate"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
