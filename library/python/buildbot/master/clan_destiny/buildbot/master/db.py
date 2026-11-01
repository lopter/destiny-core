# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The database URL and the janitor.

The URL has no host, no user and no password. libpq uses the socket
directory in the `host` query parameter and peer authentication.
A change to `c['db']` needs a restart, because a reconfiguration does not
apply it. The janitor does not delete build requests, so do not give
work to a builder that has no worker.
"""

import buildbot.configurators
from buildbot.configurators import janitor

from clan_destiny.buildbot.master import settings
from clan_destiny.buildbot.master.constants.globals import LOG_HORIZON


def initialize() -> dict[str, str]:
    """Return the value of `c['db']`."""
    return {"db_url": settings.current().database.url}


def configurators() -> list[buildbot.configurators.ConfiguratorBase]:
    """Return the janitor, which deletes old logs every day at 04:00."""
    return [janitor.JanitorConfigurator(logHorizon=LOG_HORIZON, hour=4)]
