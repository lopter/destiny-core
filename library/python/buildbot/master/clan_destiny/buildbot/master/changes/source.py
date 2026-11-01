# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The change source of the master.

The only change source is the PB listener, which the gitolite
`post-receive` hook uses. nginx denies `/change_hook`, so a web session
cannot create a change, and thus cannot select a signing policy.
"""

import buildbot.changes.base
import buildbot.changes.pb

from clan_destiny.buildbot.master import settings
from clan_destiny.buildbot.master.constants.changes import (
    PB_USER as CHANGES_PB_USER,
)


def initialize() -> list[buildbot.changes.base.ChangeSource]:
    """Return the PB change source for the gitolite hook."""
    return [
        buildbot.changes.pb.PBChangeSource(
            user=CHANGES_PB_USER,
            passwd=settings.read_secret(
                settings.current().change_source.password_path
            ),
        )
    ]
