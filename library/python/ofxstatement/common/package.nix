# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  buildPythonPackage,
  setuptools,
  ofxstatement,
}:
buildPythonPackage {
  pname = "ofxstatement-common";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ setuptools ];

  dependencies = [ ofxstatement ];
}
