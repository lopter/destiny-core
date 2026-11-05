# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `reconcile-signatures` command, which the build host runs."""

from pathlib import Path

import click

from clan_destiny.deploy_agent import config, reconcile


@click.command()
@click.option(
    "--machine",
    required=True,
    help="The machine of the closure, in the zone of the receiver.",
)
@click.option(
    "--toplevel",
    required=True,
    help="The system closure, which the receiver holds.",
)
@click.option(
    "--receiver",
    required=True,
    help="The host name of the receiver for ssh.",
)
@click.option(
    "--identity",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The ssh key that the receiver accepts for add-signatures.",
)
@click.option(
    "--known-hosts",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The only known_hosts file that ssh reads.",
)
@click.option(
    "--request-id",
    required=True,
    help="Written to the journal of the receiver, never interpreted.",
)
@click.pass_obj
def reconcile_signatures(
    cfg: config.Config,
    machine: str,
    toplevel: str,
    receiver: str,
    identity: Path,
    known_hosts: Path,
    request_id: str,
) -> None:
    """Send to the receiver the signatures of this store, for the paths
    that its copies do not vouch for.

    The last line of standard output is the report. A request that only a
    repair by hand can replace exits 0, with `repair` set in the report.
    """
    try:
        report = reconcile.reconcile(
            cfg,
            machine=machine,
            toplevel=toplevel,
            receiver=receiver,
            identity=str(identity),
            known_hosts=str(known_hosts),
            request_id=request_id,
        )
    except reconcile.ReconcileError as ex:
        raise click.ClickException(str(ex)) from ex
    click.echo(report.to_line())
