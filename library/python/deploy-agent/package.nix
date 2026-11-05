# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The deploy agent: the forced command that checks a closure and activates
# it. Each deployed machine installs it, thus it does not depend on the
# orchestrator.
#
# The agent runs `nix`, `nix-env`, `nix-store`, `systemd-run`, `systemctl`
# and `journalctl` from its PATH, and `ssh` for `reconcile-signatures` on
# the build host. The NixOS module can override `nix` with the
# `config.nix.package` of the host.
{
  lib,
  makeWrapper,
  nix,
  openssh,
  python3Packages,
  systemd,
  writeTextFile,
}:
let
  # `nix-env` and `nix-store` ship in the same package as `nix`.
  runtimeTools = [
    nix
    openssh
    systemd
  ];
in
python3Packages.buildPythonPackage (finalAttrs: {
  pname = "clan-destiny-deploy-agent";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = with python3Packages; [
    click
    cryptography
    pydantic
  ];

  nativeCheckInputs =
    runtimeTools
    ++ (with python3Packages; [
      dobles
      pytestCheckHook
    ]);

  pythonImportsCheck = [
    "clan_destiny.deploy_agent"
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath runtimeTools)
    # The script has its dependencies in `sys.path`. Unset PYTHONPATH, thus
    # an inherited value cannot hide them.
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
          ${lib.getExe' finalAttrs.finalPackage "clan-destiny-deploy-agent"} --config "$out" validate-config
        '';
      };
  };
})
