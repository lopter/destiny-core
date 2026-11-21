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
    lib.mkIf pkgs.stdenv.hostPlatform.isLinux {
      packages.claude-sandbox = pkgs.writeShellApplication {
        name = "claude-sandbox";
        runtimeInputs = with pkgs; [
          bubblewrap
          coreutils
          gawk
          gnused
          passt
        ];
        text = builtins.readFile ./claude-sandbox.sh;
      };

      packages.claude-gui-sandbox = pkgs.writeShellApplication {
        name = "claude-gui-sandbox";
        runtimeInputs = [
          config.packages.claude-sandbox
          config.packages.wl-sandbox-proxy
          pkgs.coreutils
        ];
        text = builtins.readFile ./claude-gui-sandbox.sh;
      };

      packages.claude-desktop-sandbox = pkgs.writeShellApplication {
        name = "claude-desktop-sandbox";
        runtimeInputs = [
          config.packages.claude-gui-sandbox
          pkgs.coreutils
        ];
        text = builtins.readFile ./claude-desktop-sandbox.sh;
      };
    };
}
