# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the evaluation factory, which evaluates all the built machines
of the fleet.
"""

import json
from pathlib import Path

import pytest

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    tables,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.factories import (
    eval as factories_eval,
)

from . import fixtures

DATA = fixtures.DATA

SHARED = "nsrv-aaa-shared"
OWNED_A = "wks-aaa-owned"
OWNED_B = "nsrv-bbb-owned"
UNBUILT = "wks-bbb-arm"


def test_the_fleet_builder_evaluates_every_built_machine() -> None:
    chosen = factories_eval.machines_of()
    assert chosen == sorted([SHARED, OWNED_A, OWNED_B])


def test_an_unbuilt_machine_is_never_sent_to_a_signer() -> None:
    assert UNBUILT not in factories_eval.machines_of()


def test_the_step_knows_the_machines_that_are_not_built() -> None:
    """A machine of the table is not reported as unknown to the master."""
    build = factories_eval.initialize(
        failed_scheduler="trigger-eval-failed",
        trigger_prefix="trigger-build-",
        codebase="clan-destiny",
    )
    (step,) = build.steps

    known = set(step.kwargs["known_machines"])
    assert known > set(factories_eval.machines_of())
    assert UNBUILT in known


def test_a_push_evaluates_machines_its_policy_cannot_sign_for() -> None:
    """A push evaluates the machines of other owners and the shared ones.

    An evaluation needs no signature. The signer refuses to sign for these
    machines.
    """
    chosen = factories_eval.machines_of()
    assert SHARED in chosen and OWNED_B in chosen


def test_a_fleet_with_nothing_to_build_is_a_configuration_error(
    tmp_path: Path,
) -> None:
    """A table with no built machine raises when the factory is built.

    The test reads the table from JSON, because pydantic strict mode
    accepts more from JSON than from a dictionary.
    """
    payload = json.loads((DATA / "ownership.json").read_text())
    for entry in payload["machines"].values():
        entry["buildable"] = False
    empty = tmp_path / "ownership.json"
    empty.write_text(json.dumps(payload))
    with (
        fixtures.installed(tmp_path / "alt", ownership=empty),
        pytest.raises(tables.Error, match="builds no machine"),
    ):
        factories_eval.machines_of()


def test_the_build_ends_when_the_evaluation_does() -> None:
    """The build has one step, which holds the evaluation lock.

    A builder runs one build at a time on a worker. A step that waits for
    the pipelines would make the next push wait for them too.
    """
    build = factories_eval.initialize(
        failed_scheduler="trigger-eval-failed",
        trigger_prefix="trigger-build-",
        codebase="clan-destiny",
    )
    (step,) = build.steps
    assert step.step_class.__name__ == "EvalJobs"
    (lock,) = step.kwargs["locks"]
    assert lock.lockid.name == factories_eval.eval_lock().name
