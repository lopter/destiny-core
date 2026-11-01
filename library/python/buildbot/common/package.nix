# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# A library with no program, thus it has no wrapper. It must not depend on
# buildbot or Twisted, because the evaluator and the signer hosts do not have
# them. `refs` runs `git`: each service that uses it puts `git` on its PATH.
{
  clan-destiny-common,
  git,
  python3Packages,
}:
python3Packages.buildPythonPackage {
  pname = "clan-destiny-buildbot-common";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  dependencies = [
    clan-destiny-common
    python3Packages.pydantic
  ];

  nativeCheckInputs = [
    git
  ]
  ++ (with python3Packages; [
    dobles
    pytestCheckHook
  ]);

  pythonImportsCheck = [
    "clan_destiny.buildbot.common.protocol.evaluator"
    "clan_destiny.buildbot.common.protocol.signer"
    "clan_destiny.buildbot.common.records"
    "clan_destiny.buildbot.common.refs"
  ];
}
