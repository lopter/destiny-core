# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The ownership table and the signing policy table of this codebase.

Nix writes the two tables as JSON files in the nix store. Each class
method reads its table once for each path, thus a caller does not give a
table as an argument. This module does not import buildbot, thus the
tests and `validate-config` can validate a table without a master.
"""

import functools
from collections.abc import Iterator
from pathlib import Path
from typing import Self

import pydantic
import pydantic.alias_generators
from clan_destiny.buildbot.common import refs

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import settings


def _paths() -> settings.Tables:
    """Return the paths of the two tables for this deployment."""
    return settings.current().tables


class Error(master_settings.Error):
    """A table is not usable. The message gives the rule that failed."""


class BaseModel(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class Zone(BaseModel):
    """The receiver of a zone, and its store URI."""

    #: The machine where the deploy agent adds a garbage collector root.
    #: This is a machine name, not an ssh host name. Use
    #: `Ownership.target_of` to connect to it.
    receiver: str
    #: The `grpc://host:port?ca-cert=…` store URI that the copy writes to.
    store: str


class Machine(BaseModel):
    #: The zone that receives the closures of the machine. It is null for
    #: a machine that the clan does not build, and required for the
    #: other machines.
    zone: str | None = None
    #: The host name for ssh. It must be the name in the `known_hosts`
    #: file, because the strict host key check compares the two names.
    target: str
    #: The nix system double, for `clanInternals.machines.<system>`.
    system: str
    #: The login of the owner, or null for a shared machine.
    owner: str | None = None
    #: False for a machine that the clan does not build. Such a machine
    #: gets no builders. Do not add a default: a row without this key
    #: must fail, and `extra="forbid"` does not find a missing key.
    buildable: bool

    @pydantic.model_validator(mode="after")
    def _zone_when_buildable(self) -> Self:
        if self.buildable and self.zone is None:
            raise ValueError(
                "a machine this clan builds has to name a zone, because "
                "its closure is copied to that zone's receiver and a "
                "build that resolves to no receiver would succeed and "
                "copy its result nowhere"
            )
        return self

    @property
    def zone_name(self) -> str:
        """Return the zone of the machine.

        Raises:
            Error: The machine has no zone. A machine from
                `Ownership.built` always has a zone.
        """
        if self.zone is None:
            raise Error(
                "this machine names no zone, which is how the table "
                "records a machine this clan does not build; it has no "
                "receiver and no closure is copied for it"
            )
        return self.zone


class Ownership(BaseModel):
    """The zones and the machines of the fleet."""

    zones: dict[str, Zone]
    machines: dict[str, Machine]

    @classmethod
    def built(cls) -> Iterator[tuple[str, Machine]]:
        """Yield the machines that the clan builds, sorted by name.

        The order is stable, thus a reconfiguration does not see a change
        when there is none.
        """
        table = cls._get(_paths().ownership_path)
        for name in sorted(table.machines):
            machine = table.machines[name]
            if machine.buildable:
                yield name, machine

    @classmethod
    def names(cls) -> list[str]:
        """Return the name of each machine of the table, built or not."""
        return sorted(cls._get(_paths().ownership_path).machines)

    @classmethod
    def machines_by_owner(cls) -> dict[str, tuple[str, ...]]:
        """Return the built machines of each owner.

        A machine that the clan does not build is not in the result.
        """
        owned: dict[str, list[str]] = {}
        for name, machine in cls.built():
            if machine.owner is not None:
                owned.setdefault(machine.owner, []).append(name)
        return {owner: tuple(names) for owner, names in owned.items()}

    @classmethod
    def zone_of(cls, machine: str) -> Zone:
        table = cls._get(_paths().ownership_path)
        entry = table.machines.get(machine)
        if entry is None:
            raise Error(
                f"{machine} is not in the ownership table, so neither its "
                "zone nor its receiver can be resolved"
            )
        return table.zones[entry.zone_name]

    @classmethod
    def target_of(cls, machine: str) -> str:
        """Return the host name that ssh connects to for `machine`.

        The host name can be different from the machine name. The strict
        host key check accepts only the host names of `known_hosts`.

        Raises:
            Error: `machine` is not in the table.
        """
        table = cls._get(_paths().ownership_path)
        entry = table.machines.get(machine)
        if entry is None:
            raise Error(
                f"{machine} is not in the ownership table, so its ssh "
                "target cannot be resolved. A zone receiver must be a "
                "machine of the table"
            )
        return entry.target

    @classmethod
    @functools.cache
    def _get(cls, path: Path) -> Self:
        """Read the table at `path` once.

        The file is in the nix store, thus its content cannot change while
        its path stays the same.

        Raises:
            Error: The file is missing or not valid. The message gives
                the settings key of the path.
        """
        try:
            return cls.from_path(path)
        except (OSError, ValueError) as ex:
            raise Error(
                f"the ownership table at {path} is not usable: {ex}. "
                "The path comes from `tables.ownershipPath` in this "
                "codebase's settings"
            ) from ex

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())

    @pydantic.model_validator(mode="after")
    def _zones_resolve(self) -> Self:
        wanted = {
            machine.zone
            for machine in self.machines.values()
            if machine.zone is not None
        }
        unknown = sorted(wanted - set(self.zones))
        if unknown:
            raise ValueError(
                f"the zone(s) {', '.join(unknown)} are named by a machine "
                "and are not in the zone table, so a closure built for "
                "that machine would have no receiver to be copied to"
            )
        return self


class SigningPolicy(BaseModel):
    """A signing policy, without its keys.

    The master uses a policy to select the pushes to sign. The signer
    uses its own copy of the table, and refuses a request that does not
    agree with it.
    """

    name: str
    #: The references of this policy. See `refs.RefRule`.
    ref_rule: refs.RefRule
    #: The machines that this policy can sign for. The signer checks them
    #: when it signs.
    machines: frozenset[str]
    #: The names of the signing keys, oldest first, for the web interface.
    #: There are two keys while a key rotation occurs. The master does
    #: not compare them with a signature.
    key_names: tuple[str, ...] = pydantic.Field(min_length=1)

    def accepts_ref(self, ref: str) -> bool:
        """Return True if this policy covers `ref`, as the signer does."""
        return self.ref_rule.accepts(ref)


class SigningPolicies(BaseModel):
    policies: tuple[SigningPolicy, ...] = pydantic.Field(min_length=1)

    @classmethod
    def select(cls, ref: str) -> SigningPolicy | None:
        """Return the policy of a reference, or None if no policy matches.

        Raises:
            Error: More than one policy matches `ref`. The first match
                is not used, because the policy selects the signing key.
        """
        table = cls._get(_paths().signing_policies_path)
        matched = [entry for entry in table.policies if entry.accepts_ref(ref)]
        if len(matched) > 1:
            names = ", ".join(entry.name for entry in matched)
            raise Error(
                f"{ref} is covered by the rules of {names}; the policy rules "
                "must be disjoint, or which key signs a push depends on the "
                "order of the table"
            )
        return matched[0] if matched else None

    @classmethod
    def covering(cls, machine: str) -> tuple[SigningPolicy, ...]:
        """Return the policies that can sign for `machine`, in table order."""
        table = cls._get(_paths().signing_policies_path)
        return tuple(
            entry for entry in table.policies if machine in entry.machines
        )

    @classmethod
    def cross_check(cls) -> None:
        """Make sure that each machine of a policy is in the ownership table.

        The check uses all the machines of the table, also the machines
        that the clan does not build. This method also reads the two
        tables, thus a bad file fails when the master configuration loads.

        Raises:
            Error: A table is not usable, or a policy names an unknown
                machine.
        """
        known = set(Ownership._get(_paths().ownership_path).machines)
        for entry in cls._get(_paths().signing_policies_path).policies:
            unknown = sorted(entry.machines - known)
            if unknown:
                raise Error(
                    f"policy {entry.name!r} names the machine(s) "
                    f"{', '.join(unknown)}, which are not machines this "
                    "master builds; the two generated tables disagree"
                )

    @classmethod
    @functools.cache
    def _get(cls, path: Path) -> Self:
        """Read the table at `path` once, as `Ownership._get` does.

        Raises:
            Error: The file is missing or not valid.
        """
        try:
            return cls.from_path(path)
        except (OSError, ValueError) as ex:
            raise Error(
                f"the signing policy table at {path} is not usable: "
                f"{ex}. The path comes from `tables.signingPoliciesPath` "
                "in this codebase's settings"
            ) from ex

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())


def forget() -> None:
    """Forget the two tables that were read, for the tests."""
    Ownership._get.cache_clear()
    SigningPolicies._get.cache_clear()
