# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The policy of the machine, which Nix writes into the closure.

The JSON file uses camel case names. The master cannot change the
policy.
"""

from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Annotated, Self

import pydantic
import pydantic.alias_generators

from . import protocol


class BaseModel(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


#: The name of a nix public key. `provenance` gives nix the keys as one
#: string with spaces, thus a space in a key adds a second trusted key.
KeyName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
]
#: The base64 part of `<name>:<body>`.
KeyBody = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[A-Za-z0-9+/]{40,}={0,2}$")
]
#: A full `<name>:<body>` public key.
IntegrityKey = Annotated[
    str,
    pydantic.StringConstraints(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9+/]{40,}={0,2}$"
    ),
]


class AcceptedKey(BaseModel):
    """A signing key that the machine accepts, and its signing policy."""

    name: KeyName
    key: KeyBody
    policy_name: str

    @property
    def nix_public_key(self) -> str:
        return f"{self.name}:{self.key}"


class Config(BaseModel):
    """The policy file of the deploy agent."""

    #: The pattern of the protocol applies, thus the build refuses a name
    #: that a reply cannot contain.
    machine: protocol.MachineName
    #: The keys that can authorize an activation on this machine.
    accepted_keys: tuple[AcceptedKey, ...]
    #: The keys that can vouch for the bytes of a path, but not authorize
    #: an activation. Do not merge them with `accepted_keys`, or a key of
    #: a cache can authorize an activation.
    #:
    #: The set is the same on all machines. A shared path keeps only the
    #: signature of the first policy that copied it.
    integrity_keys: tuple[IntegrityKey, ...]
    #: The caches that the recursive check reads to find signatures that
    #: the local copy of a path does not have.
    substituters: tuple[str, ...] = ()
    #: The file that the agent locks during an activation.
    lock_path: Path
    #: The time that a deployment waits for another deployment, before
    #: the agent refuses it. Keep it below the deadline of the
    #: orchestrator.
    lock_wait_sec: int = pydantic.Field(default=600, ge=0)
    #: The machines of the zone of a receiver, each with the keys that it
    #: accepts. A root is for the other machine, thus its keys apply and
    #: not the `accepted_keys` of this host.
    zone_machines: Mapping[str, tuple[AcceptedKey, ...]] = {}
    gc_roots_dir: Path = Path("/nix/var/nix/gcroots/clan-destiny")
    #: The number of closures of a machine that a receiver keeps. The
    #: minimum is two, because a deployment can still realise the older
    #: closure when the newer one arrives.
    generations_kept: int = pydantic.Field(default=3, ge=2)
    unprivileged_user: str = "clan-destiny-deploy"
    #: The home of `unprivileged_user`. nix fails if it cannot write its
    #: caches, and the user cannot write to the `/root` home.
    unprivileged_home: Path = Path("/var/cache/clan-destiny-deploy")

    @pydantic.field_validator("accepted_keys")
    @classmethod
    def _at_least_one(
        cls, value: tuple[AcceptedKey, ...]
    ) -> tuple[AcceptedKey, ...]:
        if not value:
            raise ValueError(
                "acceptedKeys must not be empty: a machine that trusts no "
                "signing key can never be deployed to, which is a silent "
                "way to take it out of the fleet"
            )
        return value

    @pydantic.field_validator("zone_machines")
    @classmethod
    def _each_machine_has_a_key(
        cls, value: Mapping[str, tuple[AcceptedKey, ...]]
    ) -> Mapping[str, tuple[AcceptedKey, ...]]:
        empty = sorted(name for name, keys in value.items() if not keys)
        if empty:
            raise ValueError(
                "these zone machines accept no signing key, so no closure "
                "could ever be rooted for them and they would drop out of "
                f"this cache one collection later: {', '.join(empty)}"
            )
        return value

    @pydantic.model_validator(mode="after")
    def _policy_keys_vouch_for_integrity(self) -> Self:
        """Make sure that each accepted key is also an integrity key.

        Otherwise, the recursive check refuses the paths that this key
        signed.

        Raises:
            ValueError: An accepted key is not in `integrity_keys`.
        """
        integrity = set(self.integrity_keys)
        missing = sorted(
            key.name
            for keys in (self.accepted_keys, *self.zone_machines.values())
            for key in keys
            if key.nix_public_key not in integrity
        )
        if missing:
            raise ValueError(
                "these accepted keys are not in integrityKeys, so the "
                "paths they signed would fail the closure check: "
                + ", ".join(missing)
            )
        return self

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())

    def integrity_public_keys(self) -> tuple[str, ...]:
        """Return the keys for the recursive check.

        The set is the same for all machines, thus a root for a zone
        machine uses it too.
        """
        return self.integrity_keys


def key_names(accepted_keys: Iterable[AcceptedKey]) -> frozenset[str]:
    return frozenset(key.name for key in accepted_keys)


def policies_for_keys(
    accepted_keys: Iterable[AcceptedKey], names: Collection[str]
) -> frozenset[str]:
    """Return the signing policies of the keys in `names`.

    Args:
        accepted_keys: The keys that the check used. On a receiver, these
            are the keys of the zone machine.
        names: The names of the keys that signed the closure.
    """
    return frozenset(
        key.policy_name for key in accepted_keys if key.name in names
    )
