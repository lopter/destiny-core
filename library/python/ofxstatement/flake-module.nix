# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      ofxstatementPkgs = pkgs.python3Packages.overrideScope (
        final: _prev: {
          ofxstatement = final.callPackage ../../../third_party/pypi/ofxstatement.nix { };
          ofxstatement-common = final.callPackage ./common/package.nix { };
          ofxstatement-us-schwab = final.callPackage ./us-schwab/package.nix { };
        }
      );
    in
    {
      devShells.ofxstatement = pkgs.mkShell {
        buildInputs = [
          ofxstatementPkgs.ofxstatement-us-schwab
          ofxstatementPkgs.ipython
        ];
      };
    };
}
