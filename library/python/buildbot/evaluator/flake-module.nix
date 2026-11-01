# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      buildbot-evaluator = pkgs.callPackage ./package.nix {
        clan-destiny-buildbot-common = config.packages.buildbot-common;
        clan-destiny-buildbot-vars-gate = config.packages.buildbot-vars-gate;
        clan-destiny-common = config.packages.common;
      };
    in
    {
      apps.buildbot-evaluator.type = "app";
      apps.buildbot-evaluator.program = "${buildbot-evaluator}/bin/clan-destiny-evaluator";

      packages.buildbot-evaluator = buildbot-evaluator;

      # A valid configuration builds, and an invalid one fails the build.
      checks.buildbot-evaluator-write-config = buildbot-evaluator.writeConfig {
        name = "evaluator.json";
        config = lib.importJSON ./tests/data/evaluator-config.json;
      };
      checks.buildbot-evaluator-write-config-invalid = pkgs.testers.testBuildFailure' {
        drv = buildbot-evaluator.writeConfig {
          name = "evaluator.json";
          config = lib.importJSON ./tests/data/evaluator-config.json // {
            peerUsers = [ ];
          };
        };
        expectedBuilderLogEntries = [ "is not a valid evaluator configuration" ];
      };

      devShells.buildbot-evaluator = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ buildbot-evaluator.nativeBuildInputs
        ++ buildbot-evaluator.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/buildbot/evaluator"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
