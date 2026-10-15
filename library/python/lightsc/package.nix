# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  buildPythonPackage,
  setuptools,
  pytestCheckHook,
}:
buildPythonPackage {
  pname = "lightsc";
  version = "1.0.0";

  src = ./.;

  pyproject = true;

  build-system = [ setuptools ];

  # The suite stands up a fake lightsd on a loopback socket and a unix socket
  # in $TMPDIR, so it needs no network and no lightsd (tests/test_client.py).
  nativeCheckInputs = [ pytestCheckHook ];
}
