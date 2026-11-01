# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `validate-config` command: check the rendered settings."""

from pathlib import Path

import click

from clan_destiny.buildbot.master import config, settings


@click.command()
@click.option(
    "--settings",
    "settings_path",
    required=True,
    type=click.Path(path_type=Path),
    help="The rendered settings file.",
)
def validate_config(settings_path: Path) -> None:
    """Exit with 0 if the master can start. The Nix checkPhase runs this.

    The command builds the configuration and gives it to `loadFromDict`.
    It does not read secrets: it only checks that their paths are
    absolute.
    """
    import buildbot.config.errors
    import buildbot.config.master

    try:
        built = settings.Settings.from_path(settings_path)
    except settings.Error as ex:
        raise click.BadParameter(str(ex), param_hint="'--settings'") from ex
    try:
        configuration = config.initialize(
            built, secret_reader=settings.placeholder_secret
        )
        loaded = buildbot.config.master.MasterConfig.loadFromDict(
            configuration, str(settings_path)
        )
    except (settings.Error, buildbot.config.errors.ConfigErrors) as ex:
        raise click.ClickException(
            f"the settings in {settings_path} do not make a configuration: {ex}"
        ) from ex
    click.echo(
        f"{len(loaded.builders)} builder(s), "
        f"{len(loaded.schedulers)} scheduler(s), "
        f"{len(loaded.workers)} worker(s), "
        f"{len(built.codebases)} codebase(s)"
    )
