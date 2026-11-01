# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The master configuration.

The `master.cfg` file that Nix generates sets `BuildmasterConfig` to the
return value of `initialize()`.
"""

from typing import Any

from clan_destiny.buildbot.master import (
    changes,
    codebases,
    db,
    settings,
    workers,
    www,
)


def initialize(
    given: settings.Settings | None = None,
    secret_reader: settings.SecretReader = settings.read_secret_file,
) -> dict[str, Any]:
    """Install the settings, and return the master configuration.

    buildbot calls this function in a thread, so it must not use the
    reactor or the network.

    Args:
        given: The settings. If None, read them from the environment.
        secret_reader: The function that reads the worker and change
            source passwords.
    """
    installed = given if given is not None else settings.Settings.from_env()
    settings.install(installed, secret_reader)
    web = installed.web

    builders, schedulers = codebases.initialize()

    return {
        "title": web.title,
        "titleURL": str(web.title_url),
        "buildbotURL": str(web.url),
        "codebaseGenerator": codebases.codebaseGenerator,
        "projects": list(codebases.projects()),
        "workers": list(workers.initialize()),
        "protocols": workers.protocols(),
        "builders": list(builders),
        "schedulers": list(schedulers),
        "change_source": list(changes.source.initialize()),
        "www": www.initialize(codebases.authz()),
        "db": db.initialize(),
        "configurators": db.configurators(),
        "secretsProviders": [],
        "buildbotNetUsageData": None,
    }
