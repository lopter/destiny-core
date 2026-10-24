# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  buildPythonApplication,
  click,
  lightsc,
  makeWrapper,
  setuptools,
}:
buildPythonApplication {
  pname = "andon";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [
    click
    lightsc
  ];

  makeWrapperArgs = [
    "--unset"
    "PYTHONPATH"
  ];
}
