# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The change filters of this codebase.

A change starts a build only if it comes from the built repository and
its reference matches a signing policy. buildbot still records the other
changes.
"""

import buildbot.changes.changes
import buildbot.changes.filter

from clan_destiny.buildbot import master
from clan_destiny.buildbot.master.codebases.clan_destiny import tables


def push_filter(repository: str) -> buildbot.changes.filter.ChangeFilter:
    """Return a filter that accepts a push to evaluate.

    Args:
        repository: The URL of the repository that this codebase builds.
    """

    def accept(change: buildbot.changes.changes.Change) -> bool:
        return master.changes.filters.is_repository(
            repository, change
        ) and has_policy(change)

    return buildbot.changes.filter.ChangeFilter(filter_fn=accept)


def has_policy(change: buildbot.changes.changes.Change) -> bool:
    """Return True if the reference of a change has a signing policy.

    Raises:
        tables.Error: More than one policy matches the reference. The
            scheduler then ignores the change, and buildbot logs the
            error.
    """
    return tables.SigningPolicies.select(change.branch or "") is not None
