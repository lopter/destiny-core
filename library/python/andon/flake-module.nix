# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { config, pkgs, ... }:
    let
      andon = pkgs.python3Packages.callPackage ./package.nix {
        inherit (config.packages) lightsc;
      };
    in
    {
      packages.andon = andon;

      devShells.andon = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        ++ andon.nativeBuildInputs
        ++ andon.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/andon"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"

            export ANDON_LIGHTSD_URL="tcp://lightsd-sfo:62010"
          '';
      };
    };
}
