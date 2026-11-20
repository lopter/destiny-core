# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The triggerable schedulers of this codebase.

Each scheduler has exactly one builder, because `trigger()` starts a
build on each builder of the scheduler. There is one scheduler for the
pipeline and one for the deployment of each machine, one for the
attributes that did not evaluate, and one for the evaluation.
"""

from collections.abc import Iterator

import buildbot.schedulers.base
import buildbot.schedulers.triggerable

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    tables,
)


def initialize() -> Iterator[
    buildbot.schedulers.base.ReconfigurableBaseScheduler
]:
    """Yield the triggerable schedulers of this codebase."""
    for machine, _ in tables.Ownership.built():
        yield buildbot.schedulers.triggerable.Triggerable(
            name=constants.scheduler_trigger_build_name(machine),
            builderNames=[constants.builder_build_name(machine)],
            codebases=[constants.CODEBASE],
        )
        yield buildbot.schedulers.triggerable.Triggerable(
            name=constants.scheduler_trigger_deploy_name(machine),
            builderNames=[constants.builder_deploy_name(machine)],
            codebases=[constants.CODEBASE],
        )
    yield buildbot.schedulers.triggerable.Triggerable(
        name=constants.SCHEDULER_EVAL_FAILED,
        builderNames=[constants.BUILDER_EVAL_FAILED],
        codebases=[constants.CODEBASE],
    )
    yield buildbot.schedulers.triggerable.Triggerable(
        name=constants.SCHEDULER_TRIGGER_EVAL,
        builderNames=[constants.BUILDER_EVAL],
        codebases=[constants.CODEBASE],
    )
