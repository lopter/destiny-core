# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

let
  buildbot = import ./buildbot.nix;
  fakeSunPkgs = _final: prev: {
    redshift = prev.callPackage ./redshift.nix { };
  };
  # It would be nice if we could inject aiosc and pymonome into the python
  # package set from here as well, but I couldn't figure out how to
  # properly setup a Python overlay using packageOverrides for that.
  monolightPkgs = final: prev: {
    lightsd = prev.callPackage ./lightsd.nix { };
    libmonome = prev.callPackage ./libmonome.nix { };
    serialosc = final.callPackage ./serialosc.nix { };
  };
  moinWiki = final: prev: {
    python2 = prev.python2.override {
      packageOverrides = _py-final: _py-prev: {
        moin = final.python2Packages.callPackage ./pypi/moin.nix { };
      };
    };
  };
  weztermBraille = _final: prev: {
    wezterm = prev.wezterm.overrideAttrs (oldAttrs: {
      patches = (oldAttrs.patches or [ ]) ++ [
        ./wezterm_custom_braille_glyphs.patch
        ./wezterm_stretch_fancy_tab_bar.patch
      ];
    });
  };
  typesHvac =
    final: prev:
    let
      packageOverrides = _py-final: _py-prev: {
        types-hvac = prev.python3Packages.callPackage ./pypi/types-hvac.nix { };
      };
    in
    {
      python3 = prev.python3.override { inherit packageOverrides; };
      python3Packages = final.python3.pkgs;
    };
in
[
  buildbot
  fakeSunPkgs
  moinWiki
  monolightPkgs
  typesHvac
  weztermBraille
]
