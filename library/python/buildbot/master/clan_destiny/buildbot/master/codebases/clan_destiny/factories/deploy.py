# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The deployment build, which sends one closure to the agent of one
machine.

The factory runs on the master-local worker, because the activation key
must not be on the build host. A forced build first finds the closure
and the vars verdict itself. The deploy step skips when the target is
offline or when the vars gate found problems.
"""

from buildbot import locks
from buildbot.process import buildstep, factory, properties, results

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    settings,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.steps import (
    clan as steps_clan,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GATE_OK as PROPERTY_CLAN_GATE_OK,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GENERATION as PROPERTY_CLAN_GENERATION,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_ONLINE as PROPERTY_CLAN_ONLINE,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_OUT_PATH as PROPERTY_NIX_OUT_PATH,
)
from clan_destiny.buildbot.master.steps import (
    generation as steps_generation,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils


def _codebase() -> settings.CodebaseSettings:
    """Return the settings of this codebase."""
    return settings.current()


def initialize(*, machine: str, target: str) -> factory.BuildFactory:
    identity = str(_codebase().deploy.master.identity_path)
    known_hosts = str(_codebase().deploy.master.known_hosts_path)
    pipeline_builder = constants.builder_build_name(machine)

    build = factory.BuildFactory()
    build.addStep(
        steps_clan.ResolveDeployInputs(
            machine=machine,
            pipeline_builder=pipeline_builder,
            doStepIf=was_forced,
            hideStepIf=hide_when_skipped,
        )
    )
    build.addStep(
        steps_clan.DeployProbe(
            machine=machine,
            target=target,
            identity=identity,
            known_hosts=known_hosts,
        )
    )
    build.addStep(
        steps_clan.Deploy(
            machine=machine,
            target=target,
            toplevel=properties.Property(PROPERTY_NIX_OUT_PATH),
            pipeline_builder=pipeline_builder,
            identity=identity,
            known_hosts=known_hosts,
            doStepIf=steps_utils.chain_do_step_if(is_online, gate_passed),
        )
    )
    if machine == master_settings.current().host.machine:
        build.addStep(
            steps_generation.Reevaluate(
                scheduler=constants.SCHEDULER_TRIGGER_EVAL,
                codebase=constants.CODEBASE,
                doStepIf=activated,
            )
        )
    return build


def machine_lock(machine: str) -> locks.MasterLock:
    """Return the lock that a deployment of `machine` holds for its full
    build.

    Deployments of different machines can run at the same time. buildbot
    identifies a master lock by its name, so each call gives the same
    lock.
    """
    return locks.MasterLock(f"deploy-{machine}")


def was_forced(step: buildstep.BuildStep) -> bool:
    """Return True if the build has no closure, as a forced build.

    The test is on the property and not on the scheduler. Thus a
    trigger that does not set the property also gets the resolve step.
    """
    return not step.hasProperty(PROPERTY_NIX_OUT_PATH)


def hide_when_skipped(step_results: int, _step: buildstep.BuildStep) -> bool:
    """Hide the resolve step when it skips, as on a triggered build."""
    return step_results == results.SKIPPED


def is_online(step: buildstep.BuildStep) -> bool:
    """Return True if the probe reached the agent on the target.

    The default is False, so the step does not deploy without an answer.
    """
    return bool(step.getProperty(PROPERTY_CLAN_ONLINE, False))


def gate_passed(step: buildstep.BuildStep) -> bool:
    """Return True if the vars gate found no problem in this closure.

    The default is False, so the step does not deploy without a verdict.
    """
    return bool(step.getProperty(PROPERTY_CLAN_GATE_OK, False))


def activated(step: buildstep.BuildStep) -> bool:
    # The deploy step sets this property only when the agent confirms the
    # activation.
    return step.hasProperty(PROPERTY_CLAN_GENERATION)
