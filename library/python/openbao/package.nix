# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# A library with no program, thus it has no wrapper.
{
  openbao,
  python3Packages,
}:
python3Packages.buildPythonPackage {
  pname = "clan-destiny-openbao";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  dependencies = with python3Packages; [
    hvac
    requests
  ];

  # `clan_destiny.openbao.testing` needs `bao`, and
  # `clan_destiny.openbao.pytest_plugin` needs pytest. They are test
  # dependencies of the packages that use these modules, not dependencies
  # of this one.
  nativeCheckInputs = [
    openbao

    python3Packages.dobles
    python3Packages.pytestCheckHook
    python3Packages.types-requests
  ];

  pythonImportsCheck = [ "clan_destiny.openbao" ];
}
