# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The path of the fixture files, and the helpers that several test
modules use."""

from collections.abc import Callable
from pathlib import Path

from clan_destiny.deploy_agent import protocol

DATA = Path(__file__).parent / "data"


def is_activation_unit(
    *, unit: str, toplevel: str, action: protocol.Action
) -> Callable[[str, list[str]], bool]:
    """Return a validator for `activate.run_unit` that accepts the unit
    `unit`, with a command that ends with the toplevel and the action."""

    def validator(name: str, argv: list[str]) -> bool:
        return name == unit and argv[-2:] == [toplevel, str(action)]

    return validator
