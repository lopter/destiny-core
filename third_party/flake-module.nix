# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    {
      packages.yubitouch = pkgs.callPackage ./yubitouch.nix { };
    };
}
