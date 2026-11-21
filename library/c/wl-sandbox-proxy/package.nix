# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  lib,
  stdenv,
  pkg-config,
  python3,
  wayland,
  wayland-protocols,
  wayland-scanner,
}:

stdenv.mkDerivation {
  pname = "wl-sandbox-proxy";
  version = "0.1.0";

  # The build tree can contain objects and binaries from a local `make`.
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./Makefile
      ./wl-sandbox-proxy.c
      (lib.fileset.fileFilter (file: file.hasExt "py") ./tests)
    ];
  };

  strictDeps = true;

  nativeBuildInputs = [
    pkg-config
    wayland-scanner
  ];

  buildInputs = [
    wayland
    wayland-protocols
  ];

  nativeCheckInputs = [
    python3.pkgs.pytest
  ];

  makeFlags = [ "PREFIX=${placeholder "out"}" ];

  doCheck = true;
  checkTarget = "check";

  meta = {
    description = "Wayland proxy that filters the globals shown to sandboxed clients";
    mainProgram = "wl-sandbox-proxy";
    license = lib.licenses.gpl3Only;
    platforms = lib.platforms.linux;
    maintainers = [ ];
  };
}
