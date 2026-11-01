# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      buildbot-changesource = pkgs.callPackage ./package.nix { };
    in
    {
      apps.buildbot-changesource.type = "app";
      apps.buildbot-changesource.program = "${buildbot-changesource}/bin/clan-destiny-git-changesource";

      packages.buildbot-changesource = buildbot-changesource;

      devShells.buildbot-changesource = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ buildbot-changesource.nativeBuildInputs
        ++ buildbot-changesource.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/buildbot/changesource"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
