# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      monfree = pkgs.python3Packages.callPackage ./package.nix { };
    in
    {
      packages.monfree = monfree;
      devShells.monfree = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.ipython
        ]
        ++ monfree.nativeBuildInputs
        ++ monfree.propagatedBuildInputs;
      };
    };
}
