# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Check the evaluator configuration at build time."""

import click

from clan_destiny.buildbot.evaluator import config


@click.command()
@click.pass_obj
def validate_config(cfg: config.Config) -> None:
    """Exit 0 if the configuration is usable. Run from the checkPhase."""
    # Do not resolve the peer accounts. A Nix build does not have the
    # user database of the host.
    click.echo(
        f"evaluator for {cfg.repository}: {cfg.workers} worker(s) of "
        f"{cfg.max_memory_size_mib} MiB, records in {cfg.records_dir}"
    )
