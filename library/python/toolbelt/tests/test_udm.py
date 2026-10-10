# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from pathlib import Path
from typing import NamedTuple

import pytest

from toolbelt.commands.utils import udm

DATA = Path(__file__).parent / "data" / "routing-policy.json"


def test_load_routing_policy_reads_the_cfr_sample() -> None:
    assert udm.load_routing_policy(DATA) == [
        udm.PolicyRule(
            udm.Family.INET6, 32498, udm.Action.LOOKUP,
            iif="br6", table="201.eth8",
        ),
        udm.PolicyRule(
            udm.Family.INET6, 32499, udm.Action.UNREACHABLE, iif="br6",
        ),
    ]


def test_load_routing_policy_rejects_non_array(tmp_path: Path) -> None:
    bad = tmp_path / "object.json"
    bad.write_text('{"family": "inet6"}')
    with pytest.raises(ValueError, match="must hold a JSON array"):
        udm.load_routing_policy(bad)


class ArgvCase(NamedTuple):
    rule: udm.PolicyRule
    add: list[str]
    delete: list[str]
    # Must match `ip rule show` verbatim (after "PREF:") for the reconcile's
    # skip-if-present compare; confirmed on the UDM (iproute2, kernel 4.19).
    show: str


ARGV_CASES: list[ArgvCase] = [
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET6, 32498, udm.Action.LOOKUP,
            iif="br6", table="201.eth8",
        ),
        ["ip", "-6", "rule", "add", "iif", "br6",
         "lookup", "201.eth8", "pref", "32498"],
        ["ip", "-6", "rule", "del", "pref", "32498"],
        "from all iif br6 lookup 201.eth8",
    ),
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET6, 32499, udm.Action.UNREACHABLE, iif="br6",
        ),
        ["ip", "-6", "rule", "add", "iif", "br6",
         "unreachable", "pref", "32499"],
        ["ip", "-6", "rule", "del", "pref", "32499"],
        "from all iif br6 unreachable",
    ),
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET, 100, udm.Action.LOOKUP,
            from_prefix="203.0.113.0/24", table="42",
        ),
        ["ip", "-4", "rule", "add", "from", "203.0.113.0/24",
         "lookup", "42", "pref", "100"],
        ["ip", "-4", "rule", "del", "pref", "100"],
        "from 203.0.113.0/24 lookup 42",
    ),
]


@pytest.mark.parametrize("case", ARGV_CASES)
def test_add_argv(case: ArgvCase) -> None:
    assert case.rule.add_argv() == case.add


@pytest.mark.parametrize("case", ARGV_CASES)
def test_del_argv(case: ArgvCase) -> None:
    assert case.rule.del_argv() == case.delete


@pytest.mark.parametrize("case", ARGV_CASES)
def test_show_body(case: ArgvCase) -> None:
    assert case.rule.show_body() == case.show


class BadCase(NamedTuple):
    raw: object
    match: str


BAD_CASES: list[BadCase] = [
    BadCase(
        {"family": "inet6", "priority": 1, "action": "lookup",
         "iif": "br6"},
        "requires 'table'",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable",
         "iif": "br6", "table": "42"},
        "only valid with action 'lookup'",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable"},
        "needs at least one selector",
    ),
    BadCase(
        {"family": "v6", "priority": 1, "action": "unreachable",
         "iif": "br6"},
        "not a valid Family",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "drop",
         "iif": "br6"},
        "not a valid Action",
    ),
    BadCase(
        {"priority": 1, "action": "unreachable", "iif": "br6"},
        "must be an object",
    ),
    BadCase(
        ["not", "an", "object"],
        "must be an object",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable",
         "iif": 6},
        "'iif' must be a string or null",
    ),
]


@pytest.mark.parametrize("case", BAD_CASES)
def test_parse_rejects(case: BadCase) -> None:
    with pytest.raises(ValueError, match=case.match):
        udm.PolicyRule.parse(case.raw)
