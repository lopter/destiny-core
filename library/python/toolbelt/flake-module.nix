# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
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
      toolbelt = pkgs.python3Packages.callPackage ./package.nix {
        inherit (config.packages) clan-destiny-openbao;
      };
    in
    {
      packages.toolbelt = toolbelt;
      checks = lib.mkIf pkgs.stdenv.hostPlatform.isLinux {
        toolbelt-ai-agents-ssh-ca =
          import ./nixos-test-ai-agents-ssh-ca.nix {
            inherit pkgs toolbelt;
            inherit (config.packages) claude-sandbox;
          }
          |> pkgs.testers.runNixOSTest;
      };
      devShells.toolbelt = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        ++ toolbelt.nativeBuildInputs
        ++ toolbelt.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/toolbelt"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
