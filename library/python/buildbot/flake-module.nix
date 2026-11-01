# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The packages of `clan_destiny.buildbot`. `clan_destiny` and
# `clan_destiny.buildbot` are namespace packages. Do not add an
# `__init__.py` at either level, because several packages install there.
{
  imports = [
    ./changesource/flake-module.nix
    ./common/flake-module.nix
    ./evaluator/flake-module.nix
    ./signer/flake-module.nix
    ./vars-gate/flake-module.nix
  ];
}
