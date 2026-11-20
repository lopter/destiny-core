# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the machine pipeline factory, and for the renderables that
select a signing policy from the branch of a build.
"""

import json
from pathlib import Path
from typing import Any, TypeVar, cast

import pytest
from buildbot import interfaces
from buildbot.process import buildstep, properties

from clan_destiny.buildbot.master.codebases.clan_destiny import tables
from clan_destiny.buildbot.master.codebases.clan_destiny.factories import (
    eval as factories_eval,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.factories import (
    machine as factories_machine,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils

from . import fixtures

_T = TypeVar("_T")


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("refs/heads/wip", "admin"),
        ("refs/heads/owner-a/feature", "user-owner-a"),
        ("refs/heads/owner-b/wip", "user-owner-b"),
    ],
    ids=["shared", "owner-a", "owner-b"],
)
def test_policy_for(branch: str, expected: str) -> None:
    selected = factories_machine.policy_for(props=_props(branch))
    assert selected.name == expected


@pytest.mark.parametrize(
    "branch",
    [
        "refs/heads/main",
        "",
        "refs/heads/wip-sneaky",
        "wip",
        "refs/heads/refs/heads/wip",
        "refs/tags/wip",
    ],
    ids=[
        "main",
        "no-branch",
        "extends-the-shared-name",
        "short-name",
        "doubled-prefix",
        "tag",
    ],
)
def test_policy_for_refuses_a_branch_with_no_policy(branch: str) -> None:
    """A branch with no policy raises, and does not get a default policy."""
    with pytest.raises(tables.Error, match="no signing policy"):
        factories_machine.policy_for(props=_props(branch))


@pytest.mark.parametrize(
    ("branch", "machine", "covered"),
    [
        ("refs/heads/wip", "nsrv-aaa-shared", True),
        ("refs/heads/wip", "wks-aaa-owned", True),
        ("refs/heads/owner-a/feature", "wks-aaa-owned", True),
        ("refs/heads/owner-a/feature", "nsrv-aaa-shared", False),
        ("refs/heads/owner-a/feature", "nsrv-bbb-owned", False),
    ],
    ids=[
        "shared-branch-shared-machine",
        "shared-branch-owned-machine",
        "own-branch-own-machine",
        "own-branch-shared-machine",
        "own-branch-someone-elses-machine",
    ],
)
def test_whether_the_policy_covers_the_machine(
    branch: str, machine: str, covered: bool
) -> None:
    """`covers` tells if the policy of the branch signs for the machine."""
    assert _render(factories_machine.covers(machine), branch) is covered


def test_the_policy_name_reaches_the_log() -> None:
    """`policy_name_of` renders the name of the policy of the branch."""
    assert (
        _render(factories_machine.policy_name_of(), "refs/heads/wip") == "admin"
    )


def test_the_reference_reaches_the_pipeline_unchanged() -> None:
    """The pipeline selects the policy from the reference that was pushed.

    buildbot copies the branch of the source stamp into the `branch`
    property of the pipeline.
    """
    pushed = "refs/heads/owner-a/feature"
    asked = _render(factories_eval.ref(), pushed)
    assert asked == pushed
    assert _render(factories_machine.covers("wks-aaa-owned"), asked) is True
    assert _render(factories_machine.policy_name_of(), asked) == "user-owner-a"


def _props(branch: str) -> properties.Properties:
    props = properties.Properties()
    props.setProperty("branch", branch, "test")
    return props


def _render(renderable: interfaces.IRenderableType[_T], branch: str) -> _T:
    """Render `renderable` with the property `branch`, without a build.

    The deferred of a renderer fires immediately.
    """
    collected: list[Any] = []
    _props(branch).render(renderable).addBoth(collected.append)
    assert collected, "the renderable did not resolve synchronously"
    outcome = collected[0]
    if isinstance(outcome, Exception):
        raise outcome
    if hasattr(outcome, "raiseException"):
        outcome.raiseException()
    # `Properties.render` has no type annotation.
    return cast(_T, outcome)


def _pipeline() -> list[Any]:
    """Return the step factories of the pipeline of one built machine."""
    machine, entry = next(iter(sorted(tables.Ownership.built())))
    build = factories_machine.initialize(
        machine=machine, entry=entry, deploy_scheduler="trigger-deploy"
    )
    return list(build.steps)


def _flag(step: Any, name: str) -> bool:
    """Return a flag of the step, from its arguments or from its class."""
    return bool(step.kwargs.get(name, getattr(step.step_class, name, False)))


def test_every_step_that_feeds_the_next_one_halts() -> None:
    """The pipeline stops at the first failure."""
    halting = [
        step.step_class.__name__
        for step in _pipeline()
        if _flag(step, "haltOnFailure")
    ]
    assert halting == [
        "Build",
        "Sign",
        "Copy",
        "AddSignatures",
        "RegisterRoot",
        "VarsVerdict",
    ]


def test_what_depends_on_no_closure_runs_anyway() -> None:
    """`DropOutLinks` and `VarsVerdict` run after a failure.

    If the out-links stay, they keep the closures of failed builds on the
    disk.
    """
    always = [
        step.step_class.__name__
        for step in _pipeline()
        if _flag(step, "alwaysRun")
    ]
    assert always == ["DropOutLinks", "VarsVerdict"]


def test_the_sign_step_outlasts_the_signer() -> None:
    """The two time limits of the sign step are `SIGN_DEADLINE_SEC`.

    The signer prints nothing until it answers, so the silence timeout is
    equal to the total time limit.
    """
    (sign,) = [
        step for step in _pipeline() if step.step_class.__name__ == "Sign"
    ]
    assert sign.kwargs["timeout"] == factories_machine.SIGN_DEADLINE_SEC
    assert sign.kwargs["maxTime"] == factories_machine.SIGN_DEADLINE_SEC


def test_the_deployment_learns_which_pipeline_build_handed_it_over() -> None:
    """The deployment gets the build number of its pipeline build."""
    (trigger,) = [
        step for step in _pipeline() if step.step_class.__name__ == "Trigger"
    ]
    handed = trigger.kwargs["set_properties"]
    assert handed["clan_source_build"] == properties.Property("buildnumber")


def test_the_deployment_gets_the_generation_that_evaluated_the_run() -> None:
    (trigger,) = [
        step for step in _pipeline() if step.step_class.__name__ == "Trigger"
    ]
    handed = trigger.kwargs["set_properties"]
    assert handed[PROPERTY_MASTER_EVALUATING_GENERATION] == properties.Property(
        PROPERTY_MASTER_EVALUATING_GENERATION
    )


def test_the_build_runs_whatever_the_cache_reported() -> None:
    """The build step has no condition, so it also runs on a local closure.

    Its out-link is the only GC root of the closure on the build host.
    The Nix garbage collector deletes each path without a root, whatever
    its age.
    """
    (build,) = [
        step for step in _pipeline() if step.step_class.__name__ == "Build"
    ]
    assert "doStepIf" not in build.kwargs
    assert getattr(build.step_class, "doStepIf", True) is True


def test_every_shell_step_on_the_build_host_holds_the_sleep_lock() -> None:
    """Each shell step holds the sleep lock of the build host.

    The build host suspends when it looks idle.
    """
    shell_steps = [
        step
        for step in _pipeline()
        if issubclass(step.step_class, buildstep.ShellMixin)
    ]
    assert [step.step_class.__name__ for step in shell_steps] == [
        "Build",
        "Sign",
        "Copy",
        "AddSignatures",
        "RegisterRoot",
        "DropOutLinks",
    ]
    for step in shell_steps:
        assert issubclass(step.step_class, steps_utils.SleepLockedShellMixin), (
            step.step_class.__name__
        )
        assert step.step_class.sleep_lock, step.step_class.__name__


def test_the_root_is_registered_on_the_ssh_target_of_the_receiver() -> None:
    """ssh connects to the host name of the receiver, not to its name.

    The receiver of a zone is a machine name. The strict host key check
    accepts only the host names of the `known_hosts` file.
    """
    (register,) = [
        step
        for step in _pipeline()
        if step.step_class.__name__ == "RegisterRoot"
    ]
    assert register.kwargs["receiver"] == "nsrv-aaa-receiver.example.invalid"


def test_the_signatures_are_added_before_the_root_and_after_the_copy() -> None:
    """`AddSignatures` runs between `Copy` and `RegisterRoot`, on the same
    condition, against the receiver of the zone."""
    steps = _pipeline()
    names = [step.step_class.__name__ for step in steps]
    index = names.index("AddSignatures")
    assert names[index - 1 : index + 2] == [
        "Copy",
        "AddSignatures",
        "RegisterRoot",
    ]
    copy, add, register = steps[index - 1 : index + 2]
    assert add.kwargs["doStepIf"] is copy.kwargs["doStepIf"]
    assert add.kwargs["doStepIf"] is register.kwargs["doStepIf"]
    assert add.kwargs["receiver"] == register.kwargs["receiver"]
    assert add.kwargs["identity"] == register.kwargs["identity"]


def test_a_receiver_outside_the_machine_table_is_refused(
    tmp_path: Path,
) -> None:
    """A zone receiver without a machine row has no ssh target."""
    table = json.loads((fixtures.DATA / "ownership.json").read_text())
    del table["machines"]["nsrv-aaa-receiver"]
    ownership = tmp_path / "ownership.json"
    ownership.write_text(json.dumps(table))
    with (
        fixtures.installed(tmp_path / "alt", ownership=ownership),
        pytest.raises(tables.Error, match="nsrv-aaa-receiver is not in"),
    ):
        _pipeline()


def test_the_out_links_are_removed_where_the_build_creates_them() -> None:
    """`DropOutLinks` removes the directory of the out-link of `Build`.

    Both shell steps run in the work directory of the build, so the two
    relative paths name the same directory.
    """
    steps = {step.step_class.__name__: step for step in _pipeline()}
    build, drop = steps["Build"], steps["DropOutLinks"]
    assert "workdir" not in build.kwargs
    assert "workdir" not in drop.kwargs
    out_link = build.kwargs["out_link"]
    out_link_dir = drop.kwargs["out_link_dir"]
    assert out_link.startswith(f"{out_link_dir}/")
