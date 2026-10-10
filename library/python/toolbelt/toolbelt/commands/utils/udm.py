# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Generate `ip rule` routing-policy commands from a reconcile policy file.

The UDM's base ruleset is owned by UniFi; these are extra rules the
reconcile re-applies on every run. This module is pure: it parses the
JSON the NixOS module renders and emits argv for `ip rule`. It does no
SSH and no process execution, so it is unit-testable on its own.
"""

import dataclasses
import enum
import json

from pathlib import Path
from typing import Any, Self


class Family(enum.Enum):
    INET = "inet"
    INET6 = "inet6"

    @property
    def ip_flag(self) -> str:
        return "-4" if self is Family.INET else "-6"


class Action(enum.Enum):
    LOOKUP = "lookup"
    UNREACHABLE = "unreachable"
    BLACKHOLE = "blackhole"
    PROHIBIT = "prohibit"


@dataclasses.dataclass(frozen=True)
class PolicyRule:
    family: Family
    priority: int
    action: Action
    iif: str | None = None
    from_prefix: str | None = None  # `from` is a Python keyword
    table: str | None = None

    @classmethod
    def parse(cls, raw: object) -> Self:
        match raw:
            case {
                "family": str(family),
                "priority": int(priority),
                "action": str(action),
                **rest,
            }:
                return cls(
                    family=Family(family),
                    priority=priority,
                    action=Action(action),
                    iif=_optional_str(rest, "iif"),
                    from_prefix=_optional_str(rest, "from"),
                    table=_optional_str(rest, "table"),
                )
            case _:
                raise ValueError(
                    "policy rule must be an object with string 'family', "
                    f"int 'priority' and string 'action'; got {raw!r}"
                )

    def __post_init__(self) -> None:
        where = f"rule pref {self.priority}"
        if self.action is Action.LOOKUP and self.table is None:
            raise ValueError(f"{where}: action 'lookup' requires 'table'")
        if self.action is not Action.LOOKUP and self.table is not None:
            msg = f"{where}: 'table' is only valid with action 'lookup'"
            raise ValueError(msg)
        if self.iif is None and self.from_prefix is None:
            msg = f"{where}: needs at least one selector ('iif' or 'from')"
            raise ValueError(msg)

    def add_argv(self) -> list[str]:
        argv = ["ip", self.family.ip_flag, "rule", "add"]
        if self.iif is not None:
            argv += ["iif", self.iif]
        if self.from_prefix is not None:
            argv += ["from", self.from_prefix]
        match self.action:
            case Action.LOOKUP:
                assert self.table is not None  # guaranteed by __post_init__
                argv += ["lookup", self.table]
            case _:
                argv.append(self.action.value)
        argv += ["pref", str(self.priority)]
        return argv

    def del_argv(self) -> list[str]:
        # Keyed on family + priority: reconcile deletes then re-adds so a
        # re-run never stacks a duplicate at the same pref.
        return [
            "ip", self.family.ip_flag, "rule", "del", "pref", str(self.priority)
        ]

    def show_body(self) -> str:
        """The rule as `ip rule show` prints it after the `PREF:` prefix
        (source first, then `iif`, then the action), whitespace-normalized.
        The reconcile compares against this so a rule already installed is
        left in place instead of being deleted and re-added, which would
        briefly blip traffic that matches it."""
        parts = [f"from {self.from_prefix or 'all'}"]
        if self.iif is not None:
            parts.append(f"iif {self.iif}")
        if self.action is Action.LOOKUP:
            assert self.table is not None  # guaranteed by __post_init__
            parts.append(f"lookup {self.table}")
        else:
            parts.append(self.action.value)
        return " ".join(parts)


def load_routing_policy(path: Path) -> list[PolicyRule]:
    with path.open() as stream:
        raw = json.load(stream)
    match raw:
        case list():
            return [PolicyRule.parse(item) for item in raw]
        case _:
            raise ValueError(
                f"policy file {path} must hold a JSON array of rules, "
                f"got {type(raw).__name__}"
            )


def _optional_str(data: dict[str, Any], key: str) -> str | None:
    match data.get(key):
        case None:
            return None
        case str(value):
            return value
        case other:
            raise ValueError(f"'{key}' must be a string or null, got {other!r}")
