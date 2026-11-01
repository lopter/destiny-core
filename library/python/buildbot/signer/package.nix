# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The signer selects the key that signs a reference, and signs the store path.
# The store command runs on the build host, and holds no key.
#
# sshd runs a forced command with a minimal environment. Thus each tool that
# the code starts with `subprocess` must be on the PATH of the wrapper.
{
  clan-destiny-buildbot-common,
  git,
  lib,
  makeWrapper,
  nix,
  openssh,
  python3Packages,
  writeTextFile,
}:
let
  runtimeTools = [
    git
    nix
    openssh
  ];
in
python3Packages.buildPythonPackage (finalAttrs: {
  pname = "clan-destiny-buildbot-signer";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [
    clan-destiny-buildbot-common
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
    "clan_destiny.buildbot.signer.commands"
    "clan_destiny.buildbot.signer.commands.store"
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath runtimeTools)
    # The wrapper puts the dependencies in `sys.path`. Remove PYTHONPATH,
    # because an inherited value can shadow them.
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
          ${lib.getExe' finalAttrs.finalPackage "clan-destiny-signer"} --config "$out" validate-config
        '';
      };
  };
})
