# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import logging

from pathlib import Path

from . import commands
from .commands.forms import AliasedGroup


@click.group(
    cls=AliasedGroup,
    aliases={"f": "forms"},
    help="Toolbelt for clan-destiny",
)
@click.option(
    "--destiny-config-out",
    envvar="DESTINY_CONFIG_OUT",
    default=None,
    type=click.Path(
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
        path_type=Path,
    ),
    help=(
        "Path to the `destiny-config` build output (a `symlinkJoin` "
        "derivation exposing JSON files at the same relative paths as their "
        "`.nix` sources). Reads `DESTINY_CONFIG_OUT` if unset. "
        "Subcommands that need it (currently `tailscale apply-*`) will fail "
        "with a hint if neither is provided."
    ),
)
@click.pass_context
def main(ctx: click.Context, destiny_config_out: Path | None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        format="[%(levelname)s] %(message)s",
    )
    ctx.ensure_object(dict)
    ctx.obj["destiny_config_out"] = destiny_config_out


main.add_command(commands.ai_agents)
main.add_command(commands.backups)
main.add_command(commands.buildbot)
main.add_command(commands.blogon)
main.add_command(commands.forms)
main.add_command(commands.gitolite)
main.add_command(commands.pentosaurus)
main.add_command(commands.pikvm)
main.add_command(commands.tailscale)
main.add_command(commands.udm)
main.add_command(commands.vault)
