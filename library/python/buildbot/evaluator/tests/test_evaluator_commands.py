# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests of the subcommand names, which the systemd units and checks use.

Click makes the names from the function names, thus a rename of a function
changes the command.
"""

from clan_destiny.buildbot.evaluator.commands import main


def test_the_subcommands_keep_their_names() -> None:
    assert sorted(main.commands) == ["resolve", "serve", "validate-config"]
