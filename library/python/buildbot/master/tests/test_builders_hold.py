# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import datetime
from typing import Any, NamedTuple

import pytest
from buildbot.data import buildrequests
from buildbot.process import buildrequest, properties
from dobles import InstanceDouble, expect  # type: ignore[import-untyped]
from twisted.internet import defer
from twisted.python import failure

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.builders import hold
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_HOLD as PROPERTY_MASTER_HOLD,
)

RUNNING = f"/nix/store/{'a' * 32}-clan-destiny-buildbot-master.json"
OLDER = f"/nix/store/{'b' * 32}-clan-destiny-buildbot-master.json"
NEW_BUILDSET = 12
OLD_BUILDSET = 11
SUBMITTED_AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class StartCase(NamedTuple):
    hold: str | None
    expected: bool


_START_CASES: dict[str, StartCase] = {
    "held": StartCase(hold=RUNNING, expected=False),
    "held-by-another-generation": StartCase(hold=OLDER, expected=True),
    "no-hold": StartCase(hold=None, expected=True),
}


@pytest.mark.parametrize(
    ("hold_value", "expected"),
    tuple(_START_CASES.values()),
    ids=tuple(_START_CASES),
)
def test_can_start_build(hold_value: str | None, expected: bool) -> None:
    props = properties.Properties()
    if hold_value is not None:
        props.setProperty(PROPERTY_MASTER_HOLD, hold_value, "master-reevaluate")
    request = InstanceDouble(
        "buildbot.process.buildrequest.BuildRequest", properties=props
    )
    running = expect(master_settings).running_generation.and_return(RUNNING)
    if hold_value is None:
        running.never()
    else:
        running.once()
    builder = InstanceDouble("buildbot.process.builder.Builder")
    worker = InstanceDouble(
        "buildbot.process.workerforbuilder.AbstractWorkerForBuilder"
    )
    assert hold.can_start_build(builder, worker, request) is expected


class CollapseCase(NamedTuple):
    new_hold: str | None
    old_hold: str | None
    #: The result of the default rule of buildbot, or None if the
    #: function must not ask it.
    default: bool | None
    expected: bool


_COLLAPSE_CASES: dict[str, CollapseCase] = {
    "held-new": CollapseCase(
        new_hold=RUNNING, old_hold=None, default=None, expected=False
    ),
    "held-old": CollapseCase(
        new_hold=None, old_hold=RUNNING, default=None, expected=False
    ),
    "both-held-default-collapses": CollapseCase(
        new_hold=RUNNING, old_hold=RUNNING, default=True, expected=True
    ),
    "both-held-default-refuses": CollapseCase(
        new_hold=RUNNING, old_hold=RUNNING, default=False, expected=False
    ),
    "neither-default-collapses": CollapseCase(
        new_hold=None, old_hold=None, default=True, expected=True
    ),
    "neither-default-refuses": CollapseCase(
        new_hold=None, old_hold=None, default=False, expected=False
    ),
    "held-by-another-generation": CollapseCase(
        new_hold=OLDER, old_hold=OLDER, default=True, expected=True
    ),
}


@pytest.mark.parametrize(
    ("new_hold", "old_hold", "default", "expected"),
    tuple(_COLLAPSE_CASES.values()),
    ids=tuple(_COLLAPSE_CASES),
)
def test_collapse_requests(
    new_hold: str | None,
    old_hold: str | None,
    default: bool | None,
    expected: bool,
) -> None:
    data = InstanceDouble("buildbot.data.connector.DataConnector")
    master = InstanceDouble("buildbot.master.BuildMaster", data=data)
    builder = InstanceDouble("buildbot.process.builder.Builder")
    new = _request(buildrequestid=2, buildsetid=NEW_BUILDSET)
    old = _request(buildrequestid=1, buildsetid=OLD_BUILDSET)
    holds = (new_hold, old_hold)
    for buildsetid, value in zip((NEW_BUILDSET, OLD_BUILDSET), holds):
        expect(data).get.with_args(
            ("buildsets", str(buildsetid), "properties")
        ).and_return(defer.succeed(_buildset_properties(value))).once()
    compared = sum(1 for value in holds if value is not None)
    expect(master_settings).running_generation.and_return(RUNNING).exactly(
        compared
    )
    rule = expect(buildrequest.BuildRequest).canBeCollapsed.with_args(
        master, new, old
    )
    if default is None:
        rule.never()
    else:
        rule.and_return(defer.succeed(default)).once()
    collapse = hold.collapse_requests(master, builder, new, old)
    assert _result(collapse) is expected


def _request(
    *, buildrequestid: int, buildsetid: int
) -> buildrequests.BuildRequestData:
    return {
        "buildrequestid": buildrequestid,
        "buildsetid": buildsetid,
        "builderid": 1,
        "priority": 0,
        "claimed": False,
        "claimed_at": None,
        "claimed_by_masterid": None,
        "complete": False,
        "results": None,
        "submitted_at": SUBMITTED_AT,
        "complete_at": None,
        "waited_for": False,
        "properties": None,
    }


def _buildset_properties(value: str | None) -> dict[str, tuple[Any, str]]:
    found: dict[str, tuple[Any, str]] = {
        "scheduler": ("trigger-eval", "Scheduler")
    }
    if value is not None:
        found[PROPERTY_MASTER_HOLD] = (value, "master-reevaluate")
    return found


def _result(deferred: defer.Deferred[Any]) -> Any:
    collected: list[Any] = []
    deferred.addBoth(collected.append)
    assert collected, "the deferred did not fire synchronously"
    outcome = collected[0]
    if isinstance(outcome, failure.Failure):
        outcome.raiseException()
    return outcome
