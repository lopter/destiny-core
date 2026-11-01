# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { lib, pkgs, ... }:
    let
      deploy-agent = pkgs.callPackage ./package.nix { };
    in
    {
      apps.deploy-agent.type = "app";
      apps.deploy-agent.program = "${deploy-agent}/bin/clan-destiny-deploy-agent";

      packages.deploy-agent = deploy-agent;

      # A valid policy builds, and an invalid one fails the build.
      checks.deploy-agent-write-config = deploy-agent.writeConfig {
        name = "deploy-agent.json";
        config = lib.importJSON ./tests/data/config.json;
      };
      checks.deploy-agent-write-config-invalid = pkgs.testers.testBuildFailure' {
        drv = deploy-agent.writeConfig {
          name = "deploy-agent.json";
          config = lib.importJSON ./tests/data/config.json // {
            integrityKeys = [ "cache.nixos.org-1:Y2FjaGUtbml4b3Mtb3JnLW9uZS1ub3QtcmVhbC1hdC1hbGw=" ];
          };
        };
        expectedBuilderLogEntries = [ "is not a valid deploy agent policy" ];
      };

      devShells.deploy-agent = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ deploy-agent.nativeBuildInputs
        ++ deploy-agent.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/deploy-agent"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
