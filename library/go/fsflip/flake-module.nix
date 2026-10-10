# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      fsflip = pkgs.callPackage ./package.nix { };
    in
    {
      packages.fsflip = fsflip;

      devShells.fsflip = pkgs.mkShell {
        packages = [
          pkgs.go
          pkgs.gopls
          pkgs.golangci-lint
          pkgs.zfs
        ];
      };

      # NixOS VM check: a node with a real ZFS pool exercising the activation,
      # boot and reaper callers. Skipped on platforms NixOS tests don't support.
      checks = pkgs.lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
        fsflip = import ./nixos-tests.nix { inherit pkgs fsflip; };
      };
    };

  # Reminder for the root flake's treefmt block:
  #   programs.gofmt.enable = true;
}
