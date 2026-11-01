# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The evaluator service and the client that a build step runs.
#
# The service runs without a login shell, thus the wrapper puts each tool
# that it runs on PATH. `systemd-inhibit` stops a suspend of the host during
# an evaluation.
{
  clan-destiny-buildbot-common,
  clan-destiny-buildbot-vars-gate,
  clan-destiny-common,
  git,
  lib,
  makeWrapper,
  nix,
  nix-eval-jobs,
  python3Packages,
  systemd,
  writeTextFile,
}:
let
  runtimeTools = [
    git
    nix
    nix-eval-jobs
    systemd
  ];
in
python3Packages.buildPythonPackage (finalAttrs: {
  pname = "clan-destiny-buildbot-evaluator";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [
    clan-destiny-buildbot-common
    clan-destiny-buildbot-vars-gate
    clan-destiny-common
    python3Packages.click
    python3Packages.pydantic
  ];

  nativeCheckInputs =
    runtimeTools
    ++ (with python3Packages; [
      dobles
      pytestCheckHook
    ]);

  pythonImportsCheck = [
    "clan_destiny.buildbot.evaluator.commands"
    "clan_destiny.buildbot.evaluator.commands.eval_jobs"
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath runtimeTools)
    # The wrapped script sets `sys.path` itself. Remove PYTHONPATH, thus an
    # inherited value cannot replace its modules.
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
          ${lib.getExe' finalAttrs.finalPackage "clan-destiny-evaluator"} --config "$out" validate-config
        '';
      };
  };
})
