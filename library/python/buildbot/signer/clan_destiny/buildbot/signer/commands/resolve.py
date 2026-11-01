# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Show what a reference resolves to, without a signature."""

import click
from clan_destiny.buildbot.common import refs

from clan_destiny.buildbot.signer import config


@click.command()
@click.argument("ref")
@click.pass_obj
def resolve(cfg: config.Config, ref: str) -> None:
    """Show what this signer would resolve REF to, without signing.

    The policy goes to standard error, and the commit goes to standard
    output.
    """
    try:
        policy = cfg.select(ref)
    except config.Error as ex:
        raise click.ClickException(str(ex)) from ex
    click.echo(
        f"{ref} belongs to the signing policy {policy.policy_name}, "
        f"which signs with {', '.join(policy.key_names)}",
        err=True,
    )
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
