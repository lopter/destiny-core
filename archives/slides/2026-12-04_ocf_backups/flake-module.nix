# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { lib, pkgs, ... }:
    let
      name = "slides-2026-12-04-ocf-backups";
      tex = pkgs.texliveBasic.withPackages (
        ps: with ps; [
          # library/tex/dc-slides.cls
          arev
          babelbib
          bera
          beamer
          inconsolata
          mathdesign
          tex-gyre
          upquote
          xkeyval
          # slides.tex
          babel-english
          fontawesome5
          pgf

          latexmk
        ]
      );
    in
    {
      packages.${name} = pkgs.stdenvNoCC.mkDerivation {
        inherit name;

        # latexmkrc finds library/tex with a path relative to this directory.
        src = lib.fileset.toSource {
          root = ../../..;
          fileset = lib.fileset.unions [
            ../../../library/tex
            ./latexmkrc
            ./slides.tex
          ];
        };

        nativeBuildInputs = [ tex ];

        buildPhase = ''
          runHook preBuild
          export HOME="$TMPDIR"
          cd archives/slides/2026-12-04_ocf_backups
          latexmk slides.tex
          runHook postBuild
        '';

        installPhase = ''
          runHook preInstall
          install -D --mode=0644 build/slides.pdf "$out/slides.pdf"
          runHook postInstall
        '';
      };

      devShells.${name} = pkgs.mkShell {
        inherit name;
        packages = [ tex ];
      };
    };
}
