# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The scheduler that starts an evaluation after a push.

The scheduler accepts all branches. The change filter selects the
repository and the references that have a signing policy.
"""

import buildbot.schedulers.base
import buildbot.schedulers.basic

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    filters,
    settings,
)
from clan_destiny.buildbot.master.constants.changes import (
    TREE_STABLE_TIMER_SEC as TREE_STABLE_TIMER_CHANGES_SEC,
)


def initialize() -> list[buildbot.schedulers.base.ReconfigurableBaseScheduler]:
    """Return the push scheduler of this codebase."""
    return [
        buildbot.schedulers.basic.AnyBranchScheduler(
            name=constants.SCHEDULER_PUSH,
            builderNames=[constants.BUILDER_EVAL],
            codebases=[constants.CODEBASE],
            change_filter=filters.push_filter(
                repository=settings.current().repository
            ),
            treeStableTimer=TREE_STABLE_TIMER_CHANGES_SEC,
        )
    ]
