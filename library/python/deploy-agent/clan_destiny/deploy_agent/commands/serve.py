# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `serve` command, which sshd runs as the forced command."""

import click

from clan_destiny.deploy_agent import config, dispatch, protocol


@click.command()
@click.option(
    "--allow",
    "allowed",
    multiple=True,
    type=click.Choice([op.value for op in protocol.Operation]),
    help=(
        "An operation this key may ask for. Repeatable. The default is "
        "none, so a forced command has to name what it authorises."
    ),
)
@click.pass_obj
def serve(cfg: config.Config, allowed: tuple[str, ...]) -> None:
    """Read one request from standard input and act on it."""
    dispatch.handle(
        cfg, frozenset(protocol.Operation(name) for name in allowed)
    )
