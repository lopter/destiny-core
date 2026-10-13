# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import collections
import logging
import pydantic
import sys

from pathlib import Path
from typing import cast

from clan_destiny.backups import config, interactive, orchestrator
from clan_destiny.backups import sshd_agent


@click.group(help="Dump and restore backups using rsync, zfs, or restic.")
@click.option(
    "--config-path",
    "-c",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Path to the configuration file that lists all backups.",
    default=Path("/etc/clan-destiny-backups.json"),
    show_default=True,
    required=True,
)
@click.pass_context
def main(ctx: click.Context, config_path: Path) -> None:
    logging.basicConfig(level=logging.INFO)
    if ctx.invoked_subcommand == "validate-config":
        ctx.obj = config_path
        return
    ctx.obj = config.load(config_path)


def _get_config(ctx: click.Context) -> config.Config:
    return cast(config.Config, ctx.obj)


@main.command(help="Dump the backups defined for this host.")
@click.option(
    "--job",
    "jobs",
    multiple=True,
    help="Only run this job (repeatable). Default: all local jobs.",
)
@click.pass_context
def dump(ctx: click.Context, jobs: tuple[str, ...]) -> None:
    try:
        orchestrator.run(_get_config(ctx), config.BackupAction.DUMP, jobs)
    except ValueError as ex:
        click.echo(str(ex), err=True)
        sys.exit(1)


@main.command(help="Restore the backups defined for this host.")
@click.option(
    "--job",
    "jobs",
    multiple=True,
    help="Only run this job (repeatable). Default: all local jobs.",
)
@click.pass_context
def restore(ctx: click.Context, jobs: tuple[str, ...]) -> None:
    try:
        orchestrator.run(_get_config(ctx), config.BackupAction.RESTORE, jobs)
    except ValueError as ex:
        click.echo(str(ex), err=True)
        sys.exit(1)


@main.command(help="Validate the config for this host.")
@click.option(
    # Useful to validate the config in `checkPhase` when generating the
    # configuration at build time with `writeTextFile`.
    "--ignore-missing-paths/--no-ignore-missing-paths",
    help="Ignore validation errors for files that don't exist",
    default=False,
    show_default=True,
)
@click.pass_context
def validate_config(ctx: click.Context, ignore_missing_paths: bool) -> None:
    try:
        _ = config.load(ctx.obj)
    except pydantic.ValidationError as exc:
        errors = exc.errors()
        if ignore_missing_paths:

            def missing_path(etype: str) -> bool:
                # `hook_not_file` is ours (config.py): a hook store path the
                # build has not realized yet is a file that does not exist,
                # which is exactly what this flag is documented to ignore.
                return etype in (
                    "path_not_file",
                    "path_not_directory",
                    "hook_not_file",
                )

            errors = [err for err in errors if not missing_path(err["type"])]
        if not errors:
            return
        click.echo(f"{len(errors)} validation errors in config:")
        errors_by_loc = collections.defaultdict(list)
        for err in errors:
            loc = ".".join(str(component) for component in err["loc"])
            errors_by_loc[loc].append(err)
        for loc in errors_by_loc:
            click.echo(f"- {loc}:")
            for err in errors_by_loc[loc]:
                click.echo(f"  - {err['msg']} (input_value={err['input']})")
        ctx.exit(1)


main.add_command(dump)
main.add_command(restore)
main.add_command(interactive.interactive)
main.add_command(interactive.interactive_issue_cert)
main.add_command(sshd_agent.sshd_agent)


if __name__ == "__main__":
    main()
