# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The factory of the evaluation build.

The build ends when the evaluation ends, and does not wait for the
machine pipelines. A waiting step would hold the only evaluation slot of
the build host.
"""

from buildbot import interfaces, locks
from buildbot.process import factory, properties

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    settings,
    tables,
)
from clan_destiny.buildbot.master.constants.globals import LOCK_EVAL
from clan_destiny.buildbot.master.steps import nix as steps_nix


def _codebase() -> settings.CodebaseSettings:
    """Return the settings of this codebase."""
    return settings.current()


def initialize(
    *,
    failed_scheduler: str,
    trigger_prefix: str,
    codebase: str,
) -> factory.BuildFactory:
    services = _codebase().services
    build = factory.BuildFactory()
    build.addStep(
        steps_nix.EvalJobs(
            ref=ref(),
            machines=machines_of(),
            known_machines=tables.Ownership.names(),
            socket_path=str(services.evaluator_socket_path),
            failed_scheduler=failed_scheduler,
            trigger_prefix=trigger_prefix,
            codebase=codebase,
            # The limits come from the deadline of the evaluator. The
            # evaluator stops first, then the client, then buildbot.
            client_timeout_sec=services.evaluator_client_timeout_sec,
            maxTime=services.evaluator_step_max_time_sec,
            locks=[eval_lock().access("exclusive")],
        )
    )
    return build


def eval_lock() -> locks.MasterLock:
    """Return the lock of the evaluation.

    It protects the memory of the evaluator host if a second worker gets
    the evaluation builder. Thus it is a master lock and not a worker
    lock.
    """
    return locks.MasterLock(LOCK_EVAL)


def ref() -> interfaces.IRenderableType[str]:
    """Return the full reference name of the build.

    Changes and force schedulers both give full names in the `branch`
    property, so the function adds no prefix.
    """
    return properties.Property("branch")


def machines_of() -> list[str]:
    """Return every machine that this master builds, sorted.

    No signing policy limits the list, so a push evaluates and builds all
    the machines. The function runs at reconfiguration, so
    `buildbot checkconfig` finds an empty list.

    Raises:
        tables.Error: The master builds no machine.
    """
    chosen = sorted(name for name, _ in tables.Ownership.built())
    if not chosen:
        raise tables.Error(
            "this master builds no machine, so there is nothing for this "
            "builder to ask the evaluator to evaluate"
        )
    return chosen
