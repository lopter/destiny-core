# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the steps and the lock of the deployment factory."""

from typing import Any

from buildbot.process import buildstep

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    tables,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.factories import (
    deploy as factories_deploy,
)


def _deployment() -> list[Any]:
    """Return the step factories of the deployment of one built machine."""
    machine, entry = next(iter(sorted(tables.Ownership.built())))
    build = factories_deploy.initialize(machine=machine, target=entry.target)
    return list(build.steps)


def _names() -> list[str]:
    return [step.step_class.__name__ for step in _deployment()]


def test_a_deployment_resolves_probes_and_activates() -> None:
    assert _names() == ["ResolveDeployInputs", "DeployProbe", "Deploy"]


def test_every_conditional_step_defaults_to_not_running() -> None:
    """Each `doStepIf` gives the safe result when the properties are absent.

    The resolve step runs when the closure is absent. The activation does
    not run.
    """
    conditions = [
        step.kwargs["doStepIf"]
        for step in _deployment()
        if "doStepIf" in step.kwargs
    ]
    assert len(conditions) == 2
    bare = _FakeStep({})
    assert [predicate(bare) for predicate in conditions] == [
        True,
        False,
    ]


def test_the_activation_checks_against_its_own_pipeline() -> None:
    """The superseded check reads the pipeline builder of the machine."""
    machine, _entry = next(iter(sorted(tables.Ownership.built())))
    deploy = _deployment()[-1]
    probe = _deployment()[1]
    assert deploy.kwargs["pipeline_builder"] == (
        constants.builder_build_name(machine)
    )
    assert deploy.kwargs["machine"] == machine
    assert probe.kwargs["machine"] == machine


def test_the_lock_is_per_machine_and_shared_by_name() -> None:
    """Each machine has one lock, and equal lock identifiers are one lock.

    buildbot finds the real lock of an identifier by its name and count.
    """
    first = factories_deploy.machine_lock("nsrv-aaa-shared")
    again = factories_deploy.machine_lock("nsrv-aaa-shared")
    other = factories_deploy.machine_lock("wks-aaa-owned")
    assert first == again
    assert first != other
    assert first.name == "deploy-nsrv-aaa-shared"
    assert first.maxCount == 1


class _FakeStep(buildstep.BuildStep):
    """A step that reads its properties from a dictionary."""

    def __init__(self, values: dict[str, Any]) -> None:
        super().__init__()
        self._values = values

    def hasProperty(self, name: str) -> bool:
        return name in self._values

    def getProperty(self, name: str, default: Any = None) -> Any:
        return self._values.get(name, default)
