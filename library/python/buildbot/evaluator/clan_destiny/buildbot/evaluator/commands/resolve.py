# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Show the commit of a reference, without an evaluation."""

import click
from clan_destiny.buildbot.common import refs

from clan_destiny.buildbot.evaluator import config


@click.command()
@click.argument("ref")
@click.pass_obj
def resolve(cfg: config.Config, ref: str) -> None:
    """Show what REF points at in this evaluator's repository."""
    try:
        click.echo(
            refs.resolve(
                repository=cfg.repository,
                ref=ref,
                timeout_sec=cfg.ls_remote_timeout_sec,
            )
        )
    except refs.ResolutionError as ex:
        raise click.ClickException(str(ex)) from ex
