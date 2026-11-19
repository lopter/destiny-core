# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# A library with no program, thus it has no wrapper.
{
  python3Packages,
}:
python3Packages.buildPythonPackage {
  pname = "clan-destiny-common";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  dependencies = [ python3Packages.systemd-python ];

  nativeCheckInputs = with python3Packages; [
    dobles
    pytestCheckHook
  ];

  pythonImportsCheck = [
    "clan_destiny.common.netstrings"
    "clan_destiny.common.substitute"
    "clan_destiny.common.systemd"
  ];
}
