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
      buildbot-signer = pkgs.callPackage ./package.nix {
        clan-destiny-buildbot-common = config.packages.buildbot-common;
      };
    in
    {
      apps.buildbot-signer.type = "app";
      apps.buildbot-signer.program = "${buildbot-signer}/bin/clan-destiny-signer";

      packages.buildbot-signer = buildbot-signer;

      # A valid configuration builds, and an invalid one fails the build.
      checks.buildbot-signer-write-config = buildbot-signer.writeConfig {
        name = "signer.json";
        config = lib.importJSON ./tests/data/signer-config.json;
      };
      checks.buildbot-signer-write-config-invalid = pkgs.testers.testBuildFailure' {
        drv = buildbot-signer.writeConfig {
          name = "signer.json";
          config = lib.importJSON ./tests/data/signer-config-overlapping.json;
        };
        expectedBuilderLogEntries = [ "is not a valid signer configuration" ];
      };

      devShells.buildbot-signer = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ buildbot-signer.nativeBuildInputs
        ++ buildbot-signer.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/buildbot/signer"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
