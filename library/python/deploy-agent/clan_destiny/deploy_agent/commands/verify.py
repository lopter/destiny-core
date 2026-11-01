# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `verify` command, which runs the provenance check without activation."""

import click

from clan_destiny.deploy_agent import config, provenance


@click.command()
@click.argument("toplevel")
@click.pass_obj
def verify(cfg: config.Config, toplevel: str) -> None:
    """Run the provenance check on TOPLEVEL without activating it."""
    try:
        signers = provenance.verify(cfg, toplevel)
    except provenance.VerificationError as ex:
        raise click.ClickException(str(ex)) from ex
    keys = ", ".join(sorted(signers))
    policies = ", ".join(
        sorted(config.policies_for_keys(cfg.accepted_keys, signers))
    )
    click.echo(
        f"{toplevel} is acceptable: signed by {keys} "
        f"(signing policy {policies})"
    )
