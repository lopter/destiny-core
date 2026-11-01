# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# A check of the generated vars of a machine, and its command line. The
# command line runs `nix eval`, thus `nix` is on the PATH.
{
  lib,
  makeWrapper,
  nix,
  python3Packages,
}:
let
  runtimeTools = [ nix ];
in
python3Packages.buildPythonPackage {
  pname = "clan-destiny-buildbot-vars-gate";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [ python3Packages.click ];

  nativeCheckInputs =
    runtimeTools
    ++ (with python3Packages; [
      dobles
      pytestCheckHook
    ]);

  pythonImportsCheck = [
    "clan_destiny.buildbot.vars_gate.cli"
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath runtimeTools)
    # The wrapper puts the dependencies in `sys.path`. An inherited
    # PYTHONPATH could hide them.
    "--unset"
    "PYTHONPATH"
  ];
}
