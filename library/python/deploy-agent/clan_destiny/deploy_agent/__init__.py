# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The deploy agent: the privileged step of a deployment.

sshd runs `serve` as the forced command of a restricted key. The agent
checks the signatures and the machine of a store path, then it sets the
system profile and activates it.
"""

import logging
import sys
from pathlib import Path

import click

from . import commands, config


@click.group()
@click.option(
    "--config",
    "config_path",
    required=True,
    envvar="CLAN_DESTINY_DEPLOY_AGENT_CONFIG",
    type=click.Path(exists=True, readable=True, path_type=Path),
    help="The Nix-rendered machine policy.",
)
@click.pass_context
def main(ctx: click.Context, config_path: Path) -> None:
    logging.basicConfig(
        level=logging.INFO, format="[%(levelname)s] %(message)s"
    )
    try:
        ctx.obj = config.Config.from_path(config_path)
    except ValueError as ex:
        raise click.ClickException(
            f"{config_path} is not a valid deploy agent policy: {ex}"
        ) from ex


main.add_command(commands.reconcile_signatures)
main.add_command(commands.serve)
main.add_command(commands.validate_config)
main.add_command(commands.verify)


if __name__ == "__main__":
    sys.exit(main())
