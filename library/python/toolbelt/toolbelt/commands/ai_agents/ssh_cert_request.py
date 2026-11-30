# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The sign request and the signer role of `ai-agents ssh-ca`.

The requester builds the request and the approver checks it, with the same
code, so that a request the requester sends is one the approver accepts."""

import base64
import binascii
import dataclasses
import datetime
import hashlib
import re

from collections.abc import Iterable, Mapping
from typing import Any, Self

ENGINE_PATH = "ssh-ai-agents-ca"
SIGNER_ROLE = "root"
#: Each workstation has its own AppRole, named after it.
APPROLE_PREFIX = "ai-agents-"
#: The `max_ttl` of the role, and the longest `ttl` of a request.
MAX_TTL_MINUTES = 60

_MACHINE = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PRINCIPAL_RE = re.compile(rf"root@({_MACHINE})")
_PRINCIPAL_SEPARATOR = ","


class Refused(Exception):
    """The request must not be sent or approved; the message says why."""


@dataclasses.dataclass(frozen=True)
class SignRequest:
    SIGN_PATH = f"{ENGINE_PATH}/sign/{SIGNER_ROLE}"
    #: The `ttl` of the control group in `ssh-ai-agents-requester.hcl`.
    CONTROL_GROUP_TTL_MINUTES = 5
    #: The largest difference between the clocks of the workstation, of
    #: OpenBao and of the machines that the last start time allows for.
    CLOCK_SKEW_MINUTES = 1
    #: OpenSSH refuses a certificate with more principals than this.
    OPENSSH_MAX_PRINCIPALS = 256
    #: What the operator can read at the prompt.
    MAX_MACHINES = 16
    #: The longest reason that fits on one line of an 80 column terminal.
    MAX_REASON_LENGTH = 60

    _KEY_TYPE = "ssh-ed25519"
    #: The wire form of an ed25519 public key: two length-prefixed strings.
    _KEY_BLOB_PREFIX = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
    _KEY_BLOB_LENGTH = len(_KEY_BLOB_PREFIX) + 32
    _PUBLIC_KEY_RE = re.compile(
        rf"{_KEY_TYPE} ([A-Za-z0-9+/=]+)(?: [!-~]{{1,64}})?"
    )
    # Words with one space between them: a run of spaces could push the end
    # of a reason to the next line of the terminal, where it reads as another
    # field.
    _WORD = r"[A-Za-z0-9_.,:/()=+-]+"
    _REASON = rf"{_WORD}(?: {_WORD})*"
    _KEY_ID_RE = re.compile(rf"ai-agents@({_MACHINE}): ({_REASON})")
    _TTL_RE = re.compile(r"([1-9][0-9]?)m")
    _APPROLE_RE = re.compile(rf"{re.escape(APPROLE_PREFIX)}({_MACHINE})")
    _REQUEST_FIELDS = frozenset(
        ("public_key", "valid_principals", "ttl", "key_id")
    )
    _SIGN_OPERATIONS = frozenset(("create", "update"))

    public_key: str
    machines: tuple[str, ...]
    ttl_minutes: int
    workstation: str
    reason: str

    @classmethod
    def from_options(
        cls,
        public_key: str,
        machines: tuple[str, ...],
        ttl_minutes: int,
        workstation: str,
        reason: str,
    ) -> Self:
        """Build the request the requester sends."""
        candidate = cls(
            public_key=public_key.strip(),
            machines=machines,
            ttl_minutes=ttl_minutes,
            workstation=workstation,
            reason=reason,
        )
        # The approver reads the request back from OpenBao in this form, so
        # checking the round trip here is checking what the approver checks.
        return cls.from_request_data(data=candidate.to_request_data())

    @classmethod
    def from_review(cls, review: Mapping[str, object]) -> Self:
        """Build the request from a `sys/control-group/request` answer."""
        path = review.get("request_path")
        if path != cls.SIGN_PATH:
            raise Refused(
                f"the request is for {path!r}, not for {cls.SIGN_PATH}"
            )
        operation = review.get("request_operation")
        is_sign = (
            isinstance(operation, str) and operation in cls._SIGN_OPERATIONS
        )
        if not is_sign:
            raise Refused(f"the request operation is {operation!r}")
        if review.get("approved") is not False:
            raise Refused("the request is already approved")
        proved_workstation = cls._workstation_of(
            entity=review.get("request_entity")
        )
        data = review.get("request_data")
        if not isinstance(data, dict):
            raise Refused("the request carries no data")
        request = cls.from_request_data(data=data)
        if request.workstation != proved_workstation:
            raise Refused(
                f"the key id names the workstation {request.workstation}, "
                f"and the request comes from the AppRole of "
                f"{proved_workstation}"
            )
        return request

    @classmethod
    def from_request_data(cls, data: Mapping[str, object]) -> Self:
        """Build the request from the payload of the sign call."""
        fields = frozenset(data)
        if fields != cls._REQUEST_FIELDS:
            extra = sorted(fields - cls._REQUEST_FIELDS)
            missing = sorted(cls._REQUEST_FIELDS - fields)
            raise Refused(
                f"the request fields differ from the expected ones: "
                f"unexpected {extra}, missing {missing}"
            )
        values: dict[str, str] = {}
        for name, value in data.items():
            if not isinstance(value, str):
                raise Refused(f"the field {name} is not a string: {value!r}")
            values[name] = value

        key_id = cls._KEY_ID_RE.fullmatch(values["key_id"])
        if key_id is None:
            raise Refused(
                f"the key id {values['key_id']!r} does not have the form "
                f"`ai-agents@<workstation>: <reason>`, with a reason made of "
                f"words that one space separates"
            )
        workstation, reason = key_id.groups()
        if len(reason) > cls.MAX_REASON_LENGTH:
            raise Refused(
                f"the reason has {len(reason)} characters, above the "
                f"maximum of {cls.MAX_REASON_LENGTH}"
            )
        machines = _machines_of(valid_principals=values["valid_principals"])
        if len(machines) > cls.MAX_MACHINES:
            raise Refused(
                f"the request names {len(machines)} machines, above the "
                f"maximum of {cls.MAX_MACHINES} for one certificate"
            )
        return cls(
            public_key=cls._checked_public_key(public_key=values["public_key"]),
            machines=machines,
            ttl_minutes=cls._ttl_minutes_of(ttl=values["ttl"]),
            workstation=workstation,
            reason=reason,
        )

    def to_request_data(self) -> dict[str, str]:
        principals = (principal_of(machine=m) for m in self.machines)
        return {
            "public_key": self.public_key,
            "valid_principals": _PRINCIPAL_SEPARATOR.join(principals),
            "ttl": f"{self.ttl_minutes}m",
            "key_id": f"ai-agents@{self.workstation}: {self.reason}",
        }

    @property
    def fingerprint(self) -> str:
        """The fingerprint as `ssh-keygen -l` prints it."""
        blob = self._key_blob_of(public_key=self.public_key)
        digest = base64.b64encode(hashlib.sha256(blob).digest())
        return f"SHA256:{digest.decode().rstrip('=')}"

    def last_start(self, approved_at: datetime.datetime) -> datetime.datetime:
        """The latest time a certificate of this request can start a
        connection, for an approval given at `approved_at`, rounded up to
        the minute.

        OpenBao signs when the session collects the certificate, which it
        can do until the request expires, and the validity starts then.
        `approved_at` is later than the arrival of the request, and the
        margin covers the clocks of OpenBao and of the machines."""
        latest = approved_at + datetime.timedelta(
            minutes=self.CONTROL_GROUP_TTL_MINUTES
            + self.ttl_minutes
            + self.CLOCK_SKEW_MINUTES
        )
        truncated = latest.replace(second=0, microsecond=0)
        if truncated == latest:
            return latest
        return truncated + datetime.timedelta(minutes=1)

    @classmethod
    def _workstation_of(cls, entity: object) -> str:
        """The workstation that OpenBao proves: the one whose AppRole logged
        in."""
        aliases = entity.get("aliases") if isinstance(entity, dict) else None
        if not isinstance(aliases, list) or len(aliases) != 1:
            raise Refused(
                f"the requester does not have exactly one identity alias: "
                f"{entity!r}"
            )
        alias = aliases[0]
        metadata = alias.get("metadata") if isinstance(alias, dict) else None
        role = metadata.get("role_name") if isinstance(metadata, dict) else None
        match = (
            cls._APPROLE_RE.fullmatch(role) if isinstance(role, str) else None
        )
        if match is None or alias.get("mount_type") != "approle":
            raise Refused(
                f"the requester is not an AppRole named "
                f"{APPROLE_PREFIX}<workstation>: {entity!r}"
            )
        return match.group(1)

    @classmethod
    def _checked_public_key(cls, public_key: str) -> str:
        cls._key_blob_of(public_key=public_key)
        return public_key

    @classmethod
    def _key_blob_of(cls, public_key: str) -> bytes:
        match = cls._PUBLIC_KEY_RE.fullmatch(public_key)
        if match is None:
            raise Refused(
                f"the public key is not one line of the form "
                f"`{cls._KEY_TYPE} <base64> [comment]`: {public_key!r}"
            )
        encoded = match.group(1)
        try:
            blob = base64.b64decode(encoded, validate=True)
        except binascii.Error as ex:
            raise Refused(f"the public key is not valid base64: {ex}") from ex
        well_formed = (
            blob.startswith(cls._KEY_BLOB_PREFIX)
            and len(blob) == cls._KEY_BLOB_LENGTH
        )
        if not well_formed:
            raise Refused(f"the public key is not an {cls._KEY_TYPE} key")
        return blob

    @classmethod
    def _ttl_minutes_of(cls, ttl: str) -> int:
        match = cls._TTL_RE.fullmatch(ttl)
        if match is None:
            raise Refused(
                f"the ttl {ttl!r} is not a number of minutes like `15m`"
            )
        minutes = int(match.group(1))
        if minutes > MAX_TTL_MINUTES:
            raise Refused(
                f"the ttl is {minutes} minutes, above the maximum of "
                f"{MAX_TTL_MINUTES} minutes"
            )
        return minutes


@dataclasses.dataclass(frozen=True)
class SignerRole:
    """The signer role `root` of the CA: the machines it signs for."""

    ROLE_PATH = f"{ENGINE_PATH}/roles/{SIGNER_ROLE}"
    #: The validity of a certificate when the request gives none.
    CERT_TTL_MINUTES = 15

    _MACHINE_RE = re.compile(_MACHINE)

    machines: tuple[str, ...]

    @classmethod
    def from_machines(cls, machines: Iterable[str]) -> Self:
        """Build the role for the machines that accept the certificates."""
        names = sorted(set(machines))
        if not names:
            raise Refused(
                f"the role {SIGNER_ROLE} would allow no principal: no "
                f"machine accepts the certificates"
            )
        invalid = [
            name for name in names if not cls._MACHINE_RE.fullmatch(name)
        ]
        if invalid:
            raise Refused(
                f"not usable in a principal: {', '.join(invalid)}; a machine "
                f"name has lower case letters, digits and hyphens"
            )
        return cls(machines=tuple(names))

    @classmethod
    def from_role_data(cls, data: Mapping[str, object]) -> Self:
        """Build the role from the answer to a read of `ROLE_PATH`."""
        allowed_users = data.get("allowed_users")
        if not isinstance(allowed_users, str) or not allowed_users:
            raise Refused(
                f"the role {SIGNER_ROLE} has no list of principals: "
                f"{allowed_users!r}"
            )
        return cls(machines=_machines_of(valid_principals=allowed_users))

    def to_role_data(self) -> dict[str, Any]:
        principals = (principal_of(machine=m) for m in self.machines)
        return {
            "key_type": "ca",
            "allow_user_certificates": True,
            "allow_host_certificates": False,
            "allow_user_key_ids": True,
            "allowed_user_key_lengths": {"ed25519": 0},
            # A request always names its principals: there is no default, and
            # the list below is never `*`, which would also let a request
            # with no principal get a certificate valid for every user.
            "default_user": "",
            "allowed_users": _PRINCIPAL_SEPARATOR.join(principals),
            "allow_empty_principals": False,
            "ttl": f"{self.CERT_TTL_MINUTES}m",
            "max_ttl": f"{MAX_TTL_MINUTES}m",
            # `none` is not the name of an option, so it rejects every
            # critical option of a request; an empty value would allow all.
            "default_critical_options": {},
            "allowed_critical_options": "none",
            # An empty value rejects every extension of a request.
            "default_extensions": {"permit-pty": ""},
            "allowed_extensions": "",
        }


def principal_of(machine: str) -> str:
    return f"root@{machine}"


def approle_of(workstation: str) -> str:
    return f"{APPROLE_PREFIX}{workstation}"


def _machines_of(valid_principals: str) -> tuple[str, ...]:
    machines: list[str] = []
    for principal in valid_principals.split(_PRINCIPAL_SEPARATOR):
        match = _PRINCIPAL_RE.fullmatch(principal)
        if match is None:
            raise Refused(
                f"the principal {principal!r} does not have the form "
                f"`root@<machine>`"
            )
        machine = match.group(1)
        if machine in machines:
            raise Refused(f"the principal {principal!r} is listed twice")
        machines.append(machine)
    return tuple(machines)
