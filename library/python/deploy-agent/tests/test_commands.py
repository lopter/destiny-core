# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the command names. The Nix side writes these names in
`authorized_keys` and in the build of the policy file.
"""

from clan_destiny.deploy_agent import main


def test_the_commands_keep_the_names_the_nix_side_spells() -> None:
    assert sorted(main.commands) == [
        "reconcile-signatures",
        "serve",
        "validate-config",
        "verify",
    ]
