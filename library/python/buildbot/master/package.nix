# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The configuration and the custom steps of the buildbot master. This is the
# only package of `clan_destiny.buildbot` that depends on buildbot.
#
# `buildbotModule` is `pkgs.buildbot` converted to a Python module by the
# caller. `buildbot-worker` is a dependency, because `LocalWorker` refuses
# to start without it. `psycopg2` is the driver of the database URL, because
# buildbot does not depend on a PostgreSQL driver.
#
# The wrapper puts nothing on the PATH: the shell steps run on the workers.
{
  buildbot-worker,
  buildbotModule,
  clan-destiny-buildbot-common,
  clan-destiny-deploy-agent,
  lib,
  makeWrapper,
  python3Packages,
  writeTextFile,
}:
python3Packages.buildPythonPackage (finalAttrs: {
  pname = "clan-destiny-buildbot-master";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [
    buildbot-worker
    buildbotModule
    clan-destiny-buildbot-common
    clan-destiny-deploy-agent
    python3Packages.click
    python3Packages.psycopg2
    python3Packages.pydantic
  ];

  nativeCheckInputs = with python3Packages; [
    dobles
    pytestCheckHook
  ];

  pythonImportsCheck = [
    "clan_destiny.buildbot.master.config"
    "clan_destiny.buildbot.master.commands"
  ];

  makeWrapperArgs = [
    # The wrapper puts the dependencies on `sys.path`. Unset PYTHONPATH, thus
    # a value from the environment cannot replace them.
    "--unset"
    "PYTHONPATH"
  ];

  passthru = {
    # Write `config` to a JSON file with the name `name`, and check the file
    # with `validate-config`. If the configuration is not valid, the build
    # fails. The check uses the final package, thus an override applies to it.
    writeConfig =
      { name, config }:
      writeTextFile {
        inherit name;
        text = builtins.toJSON config;
        checkPhase = ''
          ${lib.getExe' finalAttrs.finalPackage "clan-destiny-buildbot-master"} validate-config --settings "$out"
        '';
      };
  };
})
