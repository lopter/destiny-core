# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { lib, pkgs, ... }:
    lib.mkIf pkgs.stdenv.hostPlatform.isLinux (
      let
        wl-sandbox-proxy = pkgs.callPackage ./package.nix { };
        llvmPackages = pkgs.llvmPackages;
      in
      {
        packages.wl-sandbox-proxy = wl-sandbox-proxy;

        # clangd reads compile_commands.json, `bear -- make` writes it. Start
        # the editor from this shell: the clangd wrapper reads
        # NIX_CFLAGS_COMPILE to find the libc headers.
        devShells.wl-sandbox-proxy = pkgs.mkShell.override { stdenv = llvmPackages.stdenv; } {
          inputsFrom = [ wl-sandbox-proxy ];
          packages = [
            llvmPackages.clang-tools
            pkgs.bear
            pkgs.python3.pkgs.pytest
          ];
        };
      }
    );
}
