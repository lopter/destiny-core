# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      lightsc = pkgs.python3Packages.callPackage ./package.nix { };
    in
    {
      packages.lightsc = lightsc;

      devShells.lightsc = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.lightsd
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        ++ lightsc.nativeBuildInputs
        ++ lightsc.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/lightsc"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
          '';
      };
    };
}
