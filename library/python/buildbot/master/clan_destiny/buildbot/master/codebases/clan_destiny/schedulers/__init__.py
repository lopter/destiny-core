# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The schedulers of this codebase.

A push starts an evaluation. A build starts another build through a
triggerable scheduler. A person starts a build through a force scheduler.
"""

import itertools
from collections.abc import Iterator

import buildbot.schedulers.base

from . import force, push, triggerable


def initialize() -> Iterator[
    buildbot.schedulers.base.ReconfigurableBaseScheduler
]:
    """Return the schedulers of this codebase."""
    return itertools.chain(
        push.initialize(),
        triggerable.initialize(),
        force.initialize(),
    )
