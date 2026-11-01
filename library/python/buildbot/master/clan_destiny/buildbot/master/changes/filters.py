# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Change filter predicates that all codebases can use."""

import buildbot.changes.changes


def is_repository(
    repository: str, change: buildbot.changes.changes.Change
) -> bool:
    """Return True if the change is from `repository`."""
    return change.repository == repository
