# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  buildPythonApplication,
  click,
  dobles,
  pytest,
  setuptools,
}:
buildPythonApplication {
  pname = "qemu-backup-hooks";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [
    setuptools
  ];

  dependencies = [
    click
  ];

  nativeCheckInputs = [
    dobles
    pytest
  ];
}
