# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    let
      clan-destiny-openbao = pkgs.callPackage ./package.nix { };
    in
    {
      # Not `openbao`: that name reads as the OpenBao server.
      packages.clan-destiny-openbao = clan-destiny-openbao;

      devShells.clan-destiny-openbao = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ clan-destiny-openbao.nativeBuildInputs
        ++ clan-destiny-openbao.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/openbao"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
