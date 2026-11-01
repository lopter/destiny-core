# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The packages of `clan_destiny.buildbot`. `clan_destiny` and
# `clan_destiny.buildbot` are namespace packages. Do not add an
# `__init__.py` at either level, because several packages install there.
{
  imports = [
    ./changesource/flake-module.nix
    ./common/flake-module.nix
    ./evaluator/flake-module.nix
    ./master/flake-module.nix
    ./signer/flake-module.nix
    ./vars-gate/flake-module.nix
  ];

  perSystem =
    { config, pkgs, ... }:
    {
      # One shell for all the packages, and for `common` and `deploy-agent`,
      # which they import. Thus one mypy run checks a change to two packages.
      # This shell contains buildbot. Use the shell of a package to check
      # that the package does not import buildbot.
      devShells.buildbot = pkgs.mkShell {
        inputsFrom = [
          config.devShells.common
          config.devShells.buildbot-changesource
          config.devShells.buildbot-common
          config.devShells.buildbot-evaluator
          config.devShells.buildbot-master
          config.devShells.buildbot-signer
          config.devShells.buildbot-vars-gate
          config.devShells.deploy-agent
        ];

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export CI_ROOT="$GIT_ROOT/library/python/buildbot"
            # Put the working tree of each package first on the path.
            for pkg in \
              "$GIT_ROOT/library/python/common" \
              "$CI_ROOT/changesource" \
              "$CI_ROOT/common" \
              "$CI_ROOT/evaluator" \
              "$CI_ROOT/master" \
              "$CI_ROOT/signer" \
              "$CI_ROOT/vars-gate" \
              "$GIT_ROOT/library/python/deploy-agent"; do
              export PYTHONPATH="$pkg''${PYTHONPATH:+:$PYTHONPATH}"
              # The two libraries have no `bin/`.
              if [ -d "$pkg/bin" ]; then
                export PATH="$pkg/bin:$PATH"
              fi
            done
          '';
      };
    };
}
