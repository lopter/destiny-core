# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  cmake,
  fetchFromGitHub,
  lib,
  libevent,
  stdenv,
}:
let
  version = "1.2.1";
in
stdenv.mkDerivation {
  pname = "lightsd";
  inherit version;

  src = fetchFromGitHub {
    owner = "lopter";
    repo = "lightsd";
    rev = version;
    sha256 = "wCwV6RSwAsqxbTRii1c3SqVEzo8BZlmvyoxRpWP7n30=";
  };

  patches = [
    ./lightsd_wip.patch
  ];

  nativeBuildInputs = [
    cmake
  ];

  cmakeFlags = [
    # My CMakeLists.txt apparently doesn't set CFLAGS correctly
    # if the build type isn't specified in uppercase.
    "-DCMAKE_BUILD_TYPE=RELEASE"
    # Oldest version supported by CMake:
    "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"
  ];

  buildInputs = [
    libevent
  ];

  meta = with lib; {
    description = "A daemon to control smart bulbs";
    longDescription = ''
      lightsd acts a central point of control for your LIFX WiFi bulbs.
      lightsd should be a small, simple and fast daemon exposing an easy
      to use protocol inspired by how musicpd works.
    '';
    license = licenses.gpl3Plus;
    homepage = "https://www.lightsd.io/";
  };
}
