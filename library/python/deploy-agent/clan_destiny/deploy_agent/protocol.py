# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The requests and the replies of the deploy agent.

A request is one line of JSON on standard input. A reply is one line that
starts with `SENTINEL`.
"""

import enum
from typing import Annotated, Literal

import pydantic

# Without the annotation, mypy infers `int`, and `v: Literal[1]` fails.
PROTOCOL_VERSION: Literal[1] = 1

#: The agent does not trust the caller, thus it limits the size of a
#: request. An `add-signatures` request has one entry of about 260 bytes
#: for each signed path of the closure: 3731 entries make 0.94 MiB.
MAX_REQUEST_BYTES = 4 * 1024 * 1024

#: The prefix of the reply line. The reply is a result on standard
#: output, or an error on standard error. The lines before it are the
#: output of the activation.
SENTINEL = "clan-destiny-deploy: "


def _not_a_derivation(value: str) -> str:
    """Refuse a `.drv` path.

    The agent realises a path before it checks the signatures, and
    `nix-store --realise` builds a `.drv`. Without this check, a caller
    can run a build on the target.

    Raises:
        ValueError: The path ends with `.drv`.
    """
    if value.endswith(".drv"):
        raise ValueError(
            "a .drv path is not a system closure, and realising one would "
            "run a build this machine did not ask for"
        )
    return value


StorePath = Annotated[
    str,
    pydantic.StringConstraints(pattern=r"^/nix/store/[a-z0-9]{32}-[^\s/]+$"),
    pydantic.AfterValidator(_not_a_derivation),
]
MachineName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,63}$")
]
#: A nix signature, `<key name>:<base64>`. The agent decodes and checks the
#: base64 part itself, so that a signature that does not decode is refused
#: alone and not with the whole request.
Signature = Annotated[
    str,
    pydantic.StringConstraints(
        max_length=512, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*:\S+$"
    ),
]


class Operation(enum.StrEnum):
    """The operations of the protocol."""

    PING = "ping"
    DEPLOY = "deploy"
    REGISTER_ROOT = "register-root"
    ADD_SIGNATURES = "add-signatures"


class Action(enum.StrEnum):
    #: Write a boot entry, but do not switch.
    BOOT = "boot"
    SWITCH = "switch"


class _Request(pydantic.BaseModel):
    # Refuse unknown fields. Otherwise, a caller can add a field that the
    # agent ignores and a later step trusts.
    model_config = pydantic.ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = PROTOCOL_VERSION

    def to_line(self) -> str:
        """Return the request as a line of JSON."""
        return self.model_dump_json()


class PingRequest(_Request):
    op: Literal[Operation.PING] = Operation.PING


class DeployRequest(_Request):
    op: Literal[Operation.DEPLOY] = Operation.DEPLOY
    toplevel: StorePath
    action: Action
    request_id: str = pydantic.Field(max_length=200)


class RegisterRootRequest(_Request):
    op: Literal[Operation.REGISTER_ROOT] = Operation.REGISTER_ROOT
    machine: MachineName
    toplevel: StorePath
    request_id: str = pydantic.Field(max_length=200)


class AddSignaturesRequest(_Request):
    """Add the signatures of the build host to the copies of a receiver.

    The request has the integrity signatures of the whole closure on the
    build host, thus the receiver compares the two stores without a read
    across zones. The receiver checks only the entries of its copies that
    have no integrity signature, and adds a signature only when it
    verifies with an integrity key over its own copy of the path.
    """

    op: Literal[Operation.ADD_SIGNATURES] = Operation.ADD_SIGNATURES
    machine: MachineName
    toplevel: StorePath
    #: The signatures of each path, which must be in the closure of
    #: `toplevel`.
    signatures: dict[
        StorePath,
        Annotated[tuple[Signature, ...], pydantic.Field(min_length=1)],
    ]
    request_id: str = pydantic.Field(max_length=200)


Request = Annotated[
    PingRequest | DeployRequest | RegisterRootRequest | AddSignaturesRequest,
    pydantic.Discriminator("op"),
]
_REQUEST_ADAPTER: pydantic.TypeAdapter[Request] = pydantic.TypeAdapter(Request)


class DecodeError(Exception):
    """A request or a reply is not valid."""


def decode_request(line: bytes) -> Request:
    """Decode one request.

    Raises:
        DecodeError: The request is too long or not valid.
    """
    if len(line) > MAX_REQUEST_BYTES:
        raise DecodeError(
            f"the request is longer than {MAX_REQUEST_BYTES} bytes, which "
            "no operation of this protocol needs"
        )
    try:
        return _REQUEST_ADAPTER.validate_json(line)
    except pydantic.ValidationError as ex:
        raise DecodeError(str(ex)) from ex


class _Result(pydantic.BaseModel):
    """The fields of all replies.

    A reply ignores unknown fields, thus a newer agent can reply to an
    older orchestrator. Give each new reply field a default that means
    "not reported".
    """

    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    #: The name of this machine, or of the named machine for
    #: `register-root`. The agent never takes it from the caller.
    machine: MachineName

    def to_line(self) -> str:
        """Return the reply as a line, with `SENTINEL` first."""
        return SENTINEL + self.model_dump_json()


class PingResult(_Result):
    """The reply to `ping`, with the signing keys that the machine accepts.

    A key rotation reads these names to know when it can retire the old
    key.
    """

    op: Literal[Operation.PING] = Operation.PING
    #: The sorted names of the accepted keys, or None if the agent does
    #: not report them.
    accepted_keys: tuple[str, ...] | None = None
    #: On a receiver, the sorted key names of each zone machine, which
    #: `register-root` uses. None on a host that is not a receiver, or if
    #: the agent does not report it.
    zone_accepted_keys: dict[str, tuple[str, ...]] | None = None


class _VerifiedResult(_Result):
    """A reply to an operation that checked the signatures."""

    #: The names of the keys whose signatures are valid.
    signer: str
    #: The signing policy of these keys.
    signer_policy: str


class DeployResult(_VerifiedResult):
    """The reply to `deploy`, after the activation of a closure."""

    op: Literal[Operation.DEPLOY] = Operation.DEPLOY
    #: The generation of the system profile.
    generation: int
    #: The contents of `<toplevel>/nixos-version`.
    label: str
    action: Action


class RegisterRootResult(_VerifiedResult):
    """The reply to `register-root`, after a root pinned the closure."""

    op: Literal[Operation.REGISTER_ROOT] = Operation.REGISTER_ROOT
    #: The number of the garbage collection root. It is not a profile
    #: generation.
    root: int


class Refusal(pydantic.BaseModel):
    """A signature that the receiver did not add, and the reason."""

    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    path: str
    #: The part of the signature before `:`, or the whole signature if it
    #: has no `:`.
    key_name: str
    reason: str


class AddSignaturesResult(_Result):
    """The reply to `add-signatures`.

    A refused signature does not fail the request. The integrity check
    then refuses the path, and names it.
    """

    op: Literal[Operation.ADD_SIGNATURES] = Operation.ADD_SIGNATURES
    #: The number of signatures that the store did not have.
    added: int
    refused: tuple[Refusal, ...]
    #: The input-addressed paths of the closure whose copy has no
    #: integrity signature that verifies, and that the request has no
    #: signature for.
    unsigned: tuple[str, ...]


Result = Annotated[
    PingResult | DeployResult | RegisterRootResult | AddSignaturesResult,
    pydantic.Discriminator("op"),
]
_RESULT_ADAPTER: pydantic.TypeAdapter[Result] = pydantic.TypeAdapter(Result)


def find_result(stdout: str) -> Result:
    """Find and decode the reply in the output of one request.

    The reply is the last line that starts with `SENTINEL`. The activated
    closure can print a line that looks like a reply, but the agent
    replies after the activation.

    Raises:
        DecodeError: No line is a reply, or the reply is not valid.
    """
    return decode_result(_last_reply_line(stdout))


def _last_reply_line(stdout: str) -> str:
    """Return the last line that starts with `SENTINEL`.

    Raises:
        DecodeError: No line starts with `SENTINEL`.
    """
    replies = [
        line for line in stdout.splitlines() if line.startswith(SENTINEL)
    ]
    if not replies:
        raise DecodeError(
            f"no line of the output begins with {SENTINEL!r}, so the agent "
            "did not reply; the output above is the command's own"
        )
    return replies[-1]


def decode_result(line: str) -> Result:
    """Decode one reply line, with `SENTINEL` first.

    Raises:
        DecodeError: The line is not a valid reply.
    """
    if not line.startswith(SENTINEL):
        raise DecodeError(
            f"the line does not begin with {SENTINEL!r}, so it is not a "
            "reply from the agent"
        )
    payload = line[len(SENTINEL) :].strip()
    try:
        return _RESULT_ADAPTER.validate_json(payload)
    except pydantic.ValidationError as ex:
        raise DecodeError(
            f"the agent's reply does not match this protocol: {ex}"
        ) from ex


class RepairReason(enum.StrEnum):
    """Why `reconcile-signatures` could not add the signatures itself."""

    #: The request is longer than `MAX_REQUEST_BYTES`.
    REQUEST_TOO_LONG = "request-too-long"
    #: The forced command of the key on the receiver does not allow
    #: `add-signatures`.
    AGENT_REFUSED_OPERATION = "agent-refused-operation"


class ReconcileSignaturesReport(_Result):
    """The report of `reconcile-signatures`, on the build host.

    The command writes it, not `serve`. `machine` is the machine of the
    closure.
    """

    op: Literal["reconcile-signatures"] = "reconcile-signatures"
    #: The number of paths that the request had signatures for.
    entries: int
    added: int
    refused: tuple[Refusal, ...]
    #: The `unsigned` paths of the reply of the receiver, which no request
    #: can add a signature to. Empty when no request was made.
    unsigned: tuple[str, ...]
    #: The size of the request, or 0 when no request was made.
    request_bytes: int
    #: Set when only a repair by hand can add the signatures.
    repair: RepairReason | None


def find_report(stdout: str) -> ReconcileSignaturesReport:
    """Find and decode the report of `reconcile-signatures`.

    Raises:
        DecodeError: No line is a report, or the report is not valid.
    """
    payload = _last_reply_line(stdout)[len(SENTINEL) :].strip()
    try:
        return ReconcileSignaturesReport.model_validate_json(payload)
    except pydantic.ValidationError as ex:
        raise DecodeError(
            f"the report of reconcile-signatures is not valid: {ex}"
        ) from ex
