# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  appdirs,
  buildPythonPackage,
  fetchFromGitHub,
  lib,
  setuptools,
}:
buildPythonPackage {
  pname = "ofxstatement";

  version = "0.6.1";

  # Technically not from PyPi but eh.
  src = fetchFromGitHub {
    owner = "lopter";
    repo = "ofxstatement";
    rev = "lopter/fix-date-user-type";
    sha256 = "sha256-oCxmWBQQzayXzgqZiQpmh9ewzE3OWue5na/yKJyPXm4=";
  };

  pyproject = true;

  build-system = [ setuptools ];

  patches = [ ./ofxstatement-importlib-metadata.patch ];

  dependencies = [
    appdirs
  ];

  doCheck = false;

  meta = {
    homepage = "https://github.com/lopter/ofxstatement/tree/lopter/fix-date-user-type";
    description = "An old fork of ofxstatement that works for me";
    license = lib.licenses.gpl3Only;
  };
}
