# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Serve the evaluator socket."""

import click
from clan_destiny.buildbot.common import peers

from clan_destiny.buildbot.evaluator import config, server


@click.command()
@click.option(
    "--socket-name",
    default="clan-destiny-evaluator",
    show_default=True,
    help="The systemd socket unit's FileDescriptorName.",
)
@click.pass_obj
def serve(cfg: config.Config, socket_name: str) -> None:
    """Serve the evaluator socket."""
    try:
        server.serve(cfg, socket_name)
    except peers.PeerError as ex:
        # `serve` raises this before it listens, if an account in
        # `peerUsers` does not exist.
        raise click.ClickException(str(ex)) from ex
