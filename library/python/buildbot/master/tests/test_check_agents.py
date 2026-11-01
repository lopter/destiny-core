# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `check-agents`, which finds the agents that do not accept all
the live keys.

A table of replies replaces the ssh connections.
"""

import json
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from clan_destiny.deploy_agent import protocol as deploy_protocol

from clan_destiny.buildbot.master.codebases.clan_destiny import tables
from clan_destiny.buildbot.master.commands import check_agents

from . import fixtures


@pytest.fixture(autouse=True)
def receivers_are_fleet_machines(tmp_path: Path) -> Iterator[None]:
    """Install an ownership table in which each zone receiver is a machine.

    In the shared fixture, the receivers are not in the machine table.
    Then `check-agents` does not ping them.
    """
    table = json.loads((fixtures.DATA / "ownership.json").read_text())
    table["zones"]["aaa"]["receiver"] = "nsrv-aaa-shared"
    table["zones"]["bbb"]["receiver"] = "nsrv-bbb-owned"
    ownership = tmp_path / "ownership.json"
    ownership.write_text(json.dumps(table))
    with fixtures.installed(tmp_path / "receivers", ownership=ownership):
        yield


def _ping(
    machine: str,
    *keys: str,
    zone: dict[str, tuple[str, ...]] | None = None,
) -> tuple[int, str, str]:
    reply = deploy_protocol.PingResult(
        machine=machine, accepted_keys=keys, zone_accepted_keys=zone
    )
    return 0, reply.to_line() + "\n", ""


def _current_zone(receiver: str) -> dict[str, tuple[str, ...]] | None:
    zone = check_agents.zone_tables().get(receiver)
    if zone is None:
        return None
    return {machine: tuple(sorted(keys)) for machine, keys in zone.items()}


def _runner(
    replies: dict[str, tuple[int, str, str]],
) -> check_agents.Runner:
    """Return a runner that replies for the target in the last argument."""
    targets = {
        entry.target: machine for machine, entry in tables.Ownership.built()
    }

    def run(argv: Sequence[str], request: str) -> tuple[int, str, str]:
        assert '"op":"ping"' in request
        return replies[targets[argv[-1].split("@", 1)[1]]]

    return run


def _findings(
    replies: dict[str, tuple[int, str, str]],
) -> dict[str, str | None]:
    return {
        finding.machine: finding.problem
        for finding in check_agents.check(_runner(replies))
    }


def _all_current() -> dict[str, tuple[int, str, str]]:
    return {
        machine: _ping(
            machine,
            *sorted(check_agents.expected_keys(machine)),
            zone=_current_zone(machine),
        )
        for machine, _ in tables.Ownership.built()
    }


def test_an_owned_machine_expects_its_owner_and_the_administrator() -> None:
    assert check_agents.expected_keys("wks-aaa-owned") == frozenset(
        {"clan-admin-1", "clan-user-owner-a-1"}
    )


def test_a_fleet_that_accepts_every_live_key_is_all_ok() -> None:
    assert set(_findings(_all_current()).values()) == {None}


def test_a_machine_still_on_the_old_set_is_named() -> None:
    replies = _all_current()
    replies["wks-aaa-owned"] = _ping(
        "wks-aaa-owned", "clan-admin-1", zone=_current_zone("wks-aaa-owned")
    )

    findings = _findings(replies)

    assert findings["wks-aaa-owned"] == ("does not accept clan-user-owner-a-1")
    assert findings["nsrv-aaa-shared"] is None


def test_an_extra_key_is_not_a_problem() -> None:
    """An agent that accepts a retired key gives no finding."""
    replies = _all_current()
    replies["nsrv-aaa-shared"] = _ping(
        "nsrv-aaa-shared",
        "clan-admin-0",
        "clan-admin-1",
        zone=_current_zone("nsrv-aaa-shared"),
    )

    assert _findings(replies)["nsrv-aaa-shared"] is None


def test_a_machine_that_does_not_answer_is_named() -> None:
    replies = _all_current()
    replies["nsrv-bbb-owned"] = (
        255,
        "",
        "ssh: connect to host nsrv-bbb-owned port 22: No route to host\n",
    )

    assert _findings(replies)["nsrv-bbb-owned"] == (
        "no answer: ssh: connect to host nsrv-bbb-owned port 22: "
        "No route to host"
    )


def test_an_agent_answering_for_another_machine_is_named() -> None:
    replies = _all_current()
    replies["nsrv-bbb-owned"] = _ping("nsrv-aaa-shared", "clan-admin-1")

    assert _findings(replies)["nsrv-bbb-owned"] == (
        "answered as nsrv-aaa-shared"
    )


def test_the_fixture_has_receivers() -> None:
    """The two receivers of the fixture are machines of the fleet."""
    assert set(check_agents.zone_tables()) == {
        "nsrv-aaa-shared",
        "nsrv-bbb-owned",
    }


def test_a_receiver_lagging_for_one_of_its_machines_is_named() -> None:
    """The receiver accepts the live keys, but its zone table does not."""
    replies = _all_current()
    zone = _current_zone("nsrv-aaa-shared")
    assert zone is not None
    zone["wks-aaa-owned"] = ("clan-admin-1",)
    replies["nsrv-aaa-shared"] = _ping(
        "nsrv-aaa-shared", "clan-admin-1", zone=zone
    )

    assert _findings(replies)["nsrv-aaa-shared"] == (
        "roots wks-aaa-owned without clan-user-owner-a-1"
    )


def test_a_receiver_missing_a_machine_of_its_zone_is_named() -> None:
    replies = _all_current()
    zone = _current_zone("nsrv-aaa-shared")
    assert zone is not None
    del zone["wks-aaa-owned"]
    replies["nsrv-aaa-shared"] = _ping(
        "nsrv-aaa-shared", "clan-admin-1", zone=zone
    )

    assert _findings(replies)["nsrv-aaa-shared"] == (
        "does not root for wks-aaa-owned"
    )


def test_an_agent_older_than_the_key_names_is_named_not_misread() -> None:
    """A reply without the key names gives one finding that says so.

    The reply decodes with a "not reported" default, which is not an
    empty set of keys.
    """
    replies = _all_current()
    older = deploy_protocol.SENTINEL + '{"op":"ping","machine":"wks-aaa-owned"}'
    replies["wks-aaa-owned"] = (0, older + "\n", "")

    assert _findings(replies)["wks-aaa-owned"] == (
        "does not report the keys it accepts; deploy a newer agent"
    )


def test_a_receiver_older_than_the_zone_table_is_named() -> None:
    replies = _all_current()
    replies["nsrv-bbb-owned"] = _ping(
        "nsrv-bbb-owned", *sorted(check_agents.expected_keys("nsrv-bbb-owned"))
    )

    assert _findings(replies)["nsrv-bbb-owned"] == (
        "does not report its zone table; deploy a newer agent"
    )


def test_a_receiver_outside_the_fleet_table_is_named(tmp_path: Path) -> None:
    """A receiver that is not a built machine gives a finding."""
    with fixtures.installed(tmp_path / "outside"):
        replies = _all_current()
        findings = _findings(replies)

    assert findings["nsrv-aaa-receiver"] == (
        "is a zone receiver but not a built machine, so its zone table "
        "was not checked"
    )


def test_the_command_is_named_as_the_runbook_spells_it() -> None:
    """click derives the command name `check-agents` from the function."""
    assert check_agents.check_agents.name == "check-agents"
