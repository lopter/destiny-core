# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `clan-destiny-evaluator` program: the evaluator service and its tools.

Each subcommand needs the configuration, thus the group reads it. The
client is the separate program `clan-destiny-eval-jobs`, which has no
configuration.
"""

from pathlib import Path

import click

from clan_destiny.buildbot.evaluator import config

from . import resolve, serve, validate_config


@click.group()
@click.option(
    "--config",
    "config_path",
    required=True,
    envvar="CLAN_DESTINY_EVALUATOR_CONFIG",
    type=click.Path(exists=True, readable=True, path_type=Path),
    help="The Nix-rendered evaluator configuration.",
)
@click.pass_context
def main(ctx: click.Context, config_path: Path) -> None:
    """Resolve a git reference and evaluate the commit it points at.

    The evaluator records the result, thus a signer can check a path
    without a new evaluation.
    """
    try:
        ctx.obj = config.Config.from_path(config_path)
    except ValueError as ex:
        raise click.ClickException(
            f"{config_path} is not a valid evaluator configuration: {ex}"
        ) from ex


main.add_command(resolve.resolve)
main.add_command(serve.serve)
main.add_command(validate_config.validate_config)
