# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: AGPL-3.0-only

"""Insurance and medical form commands."""

from __future__ import annotations

from typing import Any

import click

from . import blueshield_ca
from . import ripple_fsa


class AliasedGroup(click.Group):
    """A click Group that supports explicit command aliases.

    This is a documented click pattern, see the "Command Aliases"
    section in click's extending-click documentation.
    """

    def __init__(
        self,
        *args: Any,
        aliases: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._aliases: dict[str, str] = aliases or {}

    def get_command(
        self,
        ctx: click.Context,
        cmd_name: str,
    ) -> click.Command | None:
        rv = super().get_command(ctx, cmd_name)
        if rv is not None:
            return rv
        canonical = self._aliases.get(cmd_name)
        if canonical is not None:
            return super().get_command(ctx, canonical)
        return None

    def resolve_command(
        self,
        ctx: click.Context,
        args: list[str],
    ) -> tuple[str | None, click.Command | None, list[str]]:
        # Return the canonical command name so error
        # messages don't show the alias.
        _, cmd, args = super().resolve_command(ctx, args)
        name = cmd.name if cmd is not None else None
        return name, cmd, args


@click.group(
    name="forms",
    cls=AliasedGroup,
    aliases={"bs-ca": "blueshield-ca"},
    help="Insurance and medical form commands.",
)
def forms() -> None:
    pass


forms.add_command(blueshield_ca.blueshield_ca)
forms.add_command(ripple_fsa.ripple_fsa)
