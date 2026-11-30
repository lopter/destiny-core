# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The clan-destiny-backups package, extracted from flake-module.nix into a
# callPackage-able function so `useZfs` is a real overridable formal (AR-2§5.4).
#
# `useZfs` puts the `zfs` CLI on the wrapped binary's PATH (the agent does
# `os.execvp("zfs", …)` and the client pipeline runs `zfs send`/`receive`/`list`,
# AR-2§2/AR-2§3) AND lists it in nativeCheckInputs. It is conditional because the package
# is deployed to EVERY host (`environment.systemPackages`) including ones with no
# ZFS, and the nixpkgs `zfs` userspace is Linux-only — an unconditional dep would
# make the aarch64-darwin package output fail to evaluate and bloat small IoT
# closures. `useZfs ? true` defaults on; the flake instantiation passes a
# platform-aware default and the clan-destiny module refines it per host (AR-2§5.4).
{
  lib,
  python3Packages,
  clan-destiny-openbao,
  makeWrapper,
  gzip,
  openssh,
  restic,
  rsync,
  util-linux, # findmnt
  openbao,
  zfs,
  useZfs ? true,
}:
let
  runtimeTools = [
    gzip
    openssh
    restic
    rsync
    util-linux
  ]
  ++ lib.optionals useZfs [ zfs ];
in
python3Packages.buildPythonPackage {
  pname = "backups";
  version = "0.0.1";
  src = ./.;
  pyproject = true;

  build-system = [ python3Packages.setuptools ];

  nativeBuildInputs = [ makeWrapper ];

  dependencies = [
    clan-destiny-openbao
  ]
  ++ (with python3Packages; [
    click
    pydantic
  ]);

  nativeCheckInputs = runtimeTools ++ [
    openbao

    python3Packages.dobles
    python3Packages.pytest
    # python3Packages.types-hvac
  ];

  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath runtimeTools)
    # The wrapped script bakes its deps into sys.path via site.addsitedir, so it
    # never needs PYTHONPATH; clear any inherited value so it can't inject/shadow
    # modules at runtime.
    "--unset"
    "PYTHONPATH"
  ];
}
