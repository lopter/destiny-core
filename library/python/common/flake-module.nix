# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      common = pkgs.callPackage ./package.nix { };
    in
    {
      packages.common = common;

      devShells.common = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ common.nativeBuildInputs
        ++ common.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/common"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
