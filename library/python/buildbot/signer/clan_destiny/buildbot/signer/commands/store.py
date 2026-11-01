# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""`clan-destiny-signer-store`: the forced command on the build host.

It is a separate entry point, because the build host must not have the
policy table. The forced command line gives the options, thus the caller
cannot change them.
"""

from pathlib import Path

import click

from clan_destiny.buildbot.signer import store


@click.command()
@click.option(
    "--records-dir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="The evaluator's record store, read only.",
)
@click.option(
    "--nix-daemon",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The nix-daemon binary an ssh-ng session is handed to.",
)
def main(records_dir: Path, nix_daemon: Path) -> None:
    """Serve the session of the signer: a record, or the nix daemon."""
    store.main(records_dir, nix_daemon)
