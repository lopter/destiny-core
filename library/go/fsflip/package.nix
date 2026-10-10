# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  lib,
  buildGoModule,
  makeBinaryWrapper,
  zfs,
  util-linux,
}:

buildGoModule {
  pname = "fsflip";
  version = "0.1.0";

  src = lib.cleanSource ./.;

  # Production code is stdlib-only; the sole module dependency is testify (tests
  # only). Recompute after changing go.mod with `vendorHash = lib.fakeHash` and
  # copying the hash Nix reports.
  vendorHash = "sha256-YkOcpzn5AKFMDWUYbKY8DzGMiIMSyaDfexFmXv5HNQI=";

  # subPackages is intentionally unset: `go install ./...` builds both cmd
  # binaries (the internal/ packages are libraries, so produce none), and the
  # checkPhase then runs `go test ./...` over the whole module — restricting
  # subPackages would skip the internal unit tests.

  nativeBuildInputs = [ makeBinaryWrapper ];

  # zfs(8) is required at runtime; findmnt/umount from util-linux back the mount
  # checks and the busy-unmount fallback.
  postInstall = ''
    for b in fsflip fsflip-validate-config; do
      wrapProgram "$out/bin/$b" \
        --prefix PATH : ${
          lib.makeBinPath [
            zfs
            util-linux
          ]
        }
    done
  '';

  meta = {
    description = "Declaratively manage (CRUD) ZFS filesystem datasets";
    mainProgram = "fsflip";
    license = lib.licenses.gpl3Only;
    maintainers = [ ];
  };
}
