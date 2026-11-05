# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  boto3,
  boto3-stubs,
  buildPythonApplication,
  cfssl,
  click,
  dobles,
  git,
  installShellFiles,
  openbao,
  openssh,
  ovh,
  pass,
  pexpect,
  pillow,
  pymupdf,
  pytestCheckHook,
  pyyaml,
  setuptools,
  types-pyyaml,
  weasyprint,
}:
buildPythonApplication {
  pname = "clan-destiny";
  version = "1.0.0-rc.1";

  src = ./.;

  pyproject = true;

  build-system = [
    setuptools
  ];

  dependencies = [
    boto3
    click
    ovh
    pexpect
    pillow
    pymupdf
    pyyaml
    weasyprint
  ];

  nativeBuildInputs = [
    installShellFiles
  ];

  nativeCheckInputs = [
    boto3-stubs
    dobles
    pytestCheckHook
    types-pyyaml
  ];

  # We also need to have the `clan` cli on PATH as several subcommands
  # make calls to `clan vars {set,get}`.
  #
  # However taking a dependency on clan-core from this flake is
  # undesirable because clan-core is a flake oriented towards deployments
  # and has dependencies like nix-darwin. It makes more sense to take it
  # as a dependency from our clan-destiny flake. For example, it is
  # easier to pin a custom version of clan-core directly from clan-destiny
  # (where we need it) rather than through destiny-core.
  #
  # We can wrap the toolbelt package from `clan-destiny` to add `clan`
  # back onto its PATH.
  propagatedBuildInputs = [
    cfssl
    git # `git -C` in `gitolite sync-keys`
    openbao
    openssh # ssh-keygen (`backups init-ca`); ssh/scp (`udm reconcile`)
    pass
  ];

  postInstall = ''
    installShellCompletion --cmd clan-destiny \
      --bash <(_CLAN_DESTINY_COMPLETE=bash_source $out/bin/clan-destiny) \
      --zsh <(_CLAN_DESTINY_COMPLETE=zsh_source $out/bin/clan-destiny) \
      --fish <(_CLAN_DESTINY_COMPLETE=fish_source $out/bin/clan-destiny)
  '';
}
