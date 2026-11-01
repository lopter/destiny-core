# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the ownership table and the signing policies table.

The tests read the tables from JSON fixture files, because pydantic is
less strict for JSON than for a Python dictionary. A test gives a bad
table through the settings path, because the cache uses the path as key.
"""

import json
from pathlib import Path

import pytest
from clan_destiny.buildbot.common import refs

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    tables,
)

from . import fixtures

DATA = fixtures.DATA


def test_an_unbuilt_machine_gets_nothing() -> None:
    """A machine that is not built stays in the table but gets no builder."""
    whole = tables.Ownership.from_path(DATA / "ownership.json")
    built = [name for name, _ in tables.Ownership.built()]
    assert "wks-bbb-arm" in whole.machines
    assert "wks-bbb-arm" not in built
    assert built == sorted(built)


def test_a_shared_machine_has_no_owner() -> None:
    """A shared machine has no owner role, only the administrator policy."""
    owned = tables.Ownership.machines_by_owner()
    assert "nsrv-aaa-shared" not in {
        machine for machines in owned.values() for machine in machines
    }
    assert owned == {
        "owner-a": ("wks-aaa-owned",),
        "owner-b": ("nsrv-bbb-owned",),
    }


def test_an_unbuilt_machine_is_not_in_the_owner_map() -> None:
    """The owner map does not give a role that grants nothing."""
    assert "wks-bbb-arm" not in tables.Ownership.machines_by_owner()["owner-b"]


def test_a_zone_resolves_to_a_store_uri() -> None:
    """A zone gives the full store URI, with its port."""
    zone = tables.Ownership.zone_of("nsrv-bbb-owned")
    assert zone.receiver == "nsrv-bbb-receiver"
    assert zone.store.startswith("grpc://")


def test_a_machine_outside_the_fleet_has_no_zone() -> None:
    with pytest.raises(tables.Error, match="not in the ownership table"):
        tables.Ownership.zone_of("nsrv-ccc-ghost")


def test_a_machine_whose_zone_has_no_receiver_is_refused(
    tmp_path: Path,
) -> None:
    with (
        fixtures.installed(
            tmp_path / "alt", ownership=DATA / "ownership-unknown-zone.json"
        ),
        pytest.raises(tables.Error, match="no receiver"),
    ):
        tables.Ownership.machines_by_owner()


def test_an_unreadable_table_names_the_field_and_the_path(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "absent" / "ownership.json"
    with (
        fixtures.installed(tmp_path / "alt", ownership=missing),
        pytest.raises(tables.Error) as caught,
    ):
        tables.Ownership.machines_by_owner()
    assert "tables.ownershipPath" in str(caught.value)
    assert str(missing) in str(caught.value)


def test_the_table_is_read_when_it_is_asked_for(tmp_path: Path) -> None:
    """The table is read on each call, from the path the settings give."""
    assert "wks-aaa-owned" in tables.Ownership.machines_by_owner()["owner-a"]
    payload = json.loads((DATA / "ownership.json").read_text())
    payload["machines"]["wks-aaa-owned"]["owner"] = "owner-b"
    other = tmp_path / "ownership.json"
    other.write_text(json.dumps(payload))
    with fixtures.installed(tmp_path / "alt", ownership=other):
        by_owner = tables.Ownership.machines_by_owner()
    assert "wks-aaa-owned" in by_owner["owner-b"]


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("refs/heads/wip", "admin"),
        ("refs/heads/owner-a/feature", "user-owner-a"),
        ("refs/heads/owner-b/wip", "user-owner-b"),
        ("refs/heads/main", None),
        ("refs/heads/wip-sneaky", None),
        ("refs/tags/v1", None),
    ],
    ids=[
        "shared",
        "owner-a",
        "owner-b",
        "main",
        "extends-the-shared-name",
        "tag",
    ],
)
def test_select(ref: str, expected: str | None) -> None:
    """A reference that matches no policy selects `None`, not an error."""
    selected = tables.SigningPolicies.select(ref)
    assert (selected.name if selected else None) == expected


@pytest.mark.parametrize(
    "ref",
    ["wip", "owner-a/feature", "refs/tags/wip", "refs/heads/refs/heads/wip"],
    ids=["short-shared", "short-owner", "tag-named-like-a-branch", "doubled"],
)
def test_anything_but_a_full_branch_reference_selects_nothing(
    ref: str,
) -> None:
    assert tables.SigningPolicies.select(ref) is None


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        ("nsrv-aaa-shared", ["admin"]),
        ("wks-aaa-owned", ["admin", "user-owner-a"]),
        ("wks-zzz-unknown", []),
    ],
    ids=["shared", "owned", "unknown"],
)
def test_covering(machine: str, expected: list[str]) -> None:
    """`covering` gives each policy that can sign for a machine, in order."""
    assert [
        policy.name for policy in tables.SigningPolicies.covering(machine)
    ] == expected


def test_overlapping_rules_are_refused(tmp_path: Path) -> None:
    """Two rules that match one reference are refused."""
    with (
        fixtures.installed(
            tmp_path / "alt",
            signing_policies=DATA / "signing-policies-overlapping.json",
        ),
        pytest.raises(tables.Error, match="disjoint"),
    ):
        tables.SigningPolicies.select("refs/heads/wip")


def test_a_policy_may_name_an_unbuilt_machine() -> None:
    """The model accepts this, but the Nix generator does not emit it."""
    tables.SigningPolicies.cross_check()
    whole = tables.SigningPolicies.from_path(DATA / "signing-policies.json")
    by_owner_b = next(
        entry for entry in whole.policies if entry.name == "user-owner-b"
    )
    assert "wks-bbb-arm" in by_owner_b.machines


def test_a_policy_naming_a_machine_outside_the_fleet_is_refused(
    tmp_path: Path,
) -> None:
    with (
        fixtures.installed(
            tmp_path / "alt",
            signing_policies=DATA / "signing-policies-unknown-machine.json",
        ),
        pytest.raises(tables.Error, match="nsrv-ccc-ghost"),
    ):
        tables.SigningPolicies.cross_check()


def test_an_unusable_table_is_a_settings_error(tmp_path: Path) -> None:
    """`validate-config` shows a bad table as a message, not a traceback."""
    with (
        fixtures.installed(
            tmp_path / "alt",
            signing_policies=DATA / "signing-policies-unknown-machine.json",
        ),
        pytest.raises(master_settings.Error),
    ):
        tables.SigningPolicies.cross_check()


@pytest.mark.parametrize(
    "rule",
    [
        {"kind": "regex", "pattern": "^refs/heads/wip$"},
        {"kind": "literal"},
        {"kind": "ownerPrefix", "prefix": ""},
        {"kind": "literal", "ref": "refs/heads/wip", "extra": 1},
    ],
    ids=["no-such-kind", "no-ref", "empty-prefix", "field-too-many"],
)
def test_a_rule_the_model_does_not_declare_is_refused(
    rule: dict[str, object],
) -> None:
    """The model refuses an unknown kind, a missing field and an extra field."""
    payload = json.loads((DATA / "signing-policies.json").read_text())
    payload["policies"][0]["refRule"] = rule
    with pytest.raises(ValueError):
        tables.SigningPolicies.model_validate_json(json.dumps(payload))


def test_the_two_tables_read_one_rule_the_same_way() -> None:
    """`accepts_ref` gives the answer of `refs.RefRule`, as the signer does."""
    whole = tables.SigningPolicies.from_path(DATA / "signing-policies.json")
    candidates = (
        "refs/heads/wip",
        "refs/heads/wip/topic",
        "refs/heads/owner-a",
        "refs/heads/owner-a/topic",
        "refs/heads/owner-abc/topic",
        "refs/heads/owner-b/topic",
        "refs/tags/owner-a/topic",
    )
    for policy in whole.policies:
        assert isinstance(policy.ref_rule, (refs.LiteralRef, refs.OwnerPrefix))
        for candidate in candidates:
            accepted = policy.ref_rule.accepts(candidate)
            assert policy.accepts_ref(candidate) is accepted
    rule = refs.OwnerPrefix(kind="ownerPrefix", prefix="refs/heads/owner-a")
    for ref, expected in (
        ("refs/heads/owner-a/topic", True),
        ("refs/heads/owner-abc/topic", False),
    ):
        assert rule.accepts(ref) is expected
