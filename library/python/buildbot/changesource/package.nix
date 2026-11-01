# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The `post-receive` hook client that the gitolite host runs. The hook
# reads the pushed commits with `git`, thus `git` is on the PATH.
{
  git,
  lib,
  makeWrapper,
  python3Packages,
}:
let
  runtimeTools = [ git ];
in
python3Packages.buildPythonPackage {
  pname = "clan-destiny-buildbot-changesource";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies =
    with python3Packages;
    [
      click
      twisted
    ]
    # A `tls:` client endpoint imports pyOpenSSL and service-identity when
    # it connects. `twisted` alone does not contain them.
    ++ twisted.optional-dependencies.tls;

  nativeCheckInputs =
    runtimeTools
    ++ (with python3Packages; [
      dobles
      pytestCheckHook
    ]);

  pythonImportsCheck = [
    "clan_destiny.buildbot.changesource.git"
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
