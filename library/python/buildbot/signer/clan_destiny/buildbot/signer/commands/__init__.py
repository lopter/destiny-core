# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""`clan-destiny-signer`: the signer and its operator commands.

The group reads the policy table, and gives it to each subcommand as a
`Config`. sshd gives no environment to a forced command, thus the forced
command gives `--config`. The environment variable is for an operator.
"""

from pathlib import Path

import click

from clan_destiny.buildbot.signer import config

from . import check, resolve, serve, validate_config


@click.group()
@click.option(
    "--config",
    "config_path",
    required=True,
    envvar="CLAN_DESTINY_SIGNER_CONFIG",
    type=click.Path(exists=True, readable=True, path_type=Path),
    help="The Nix-rendered signing policy table.",
)
@click.pass_context
def main(ctx: click.Context, config_path: Path) -> None:
    """Resolve a git reference, and sign what it evaluates to.

    The reference selects the signing policy, and thus the key. The signer
    signs only the path that the evaluator recorded for the machine, at
    the commit of the reference. The signer does not evaluate, because
    evaluation runs pushed code, and this account can read the keys.
    """
    try:
        ctx.obj = config.Config.from_path(config_path)
    except ValueError as ex:
        raise click.ClickException(
            f"{config_path} is not a valid signer configuration: {ex}"
        ) from ex


main.add_command(check.check)
main.add_command(resolve.resolve)
main.add_command(serve.serve)
main.add_command(validate_config.validate_config)
