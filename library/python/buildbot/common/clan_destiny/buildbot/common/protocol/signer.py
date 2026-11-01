# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The messages of the signer: a request and its answer, one line each.

sshd runs the signer as a forced command. The request has no commit: the
signer resolves the reference itself, thus a caller cannot select an old
evaluation. The signer signs the path only if the record of the commit
has the same path for the machine.
"""

import enum
from typing import Annotated, Literal

import pydantic

from clan_destiny.buildbot.common import wire


class Operation(enum.StrEnum):
    SIGN = "sign"


class SignRequest(wire.Request):
    op: Literal[Operation.SIGN]
    ref: wire.RefName
    machine: wire.MachineName
    toplevel: wire.StorePath


Request = Annotated[SignRequest, pydantic.Discriminator("op")]
_REQUEST_ADAPTER: pydantic.TypeAdapter[Request] = pydantic.TypeAdapter(Request)


def decode_request(line: bytes) -> Request:
    return wire.decode(_REQUEST_ADAPTER, line)


#: The exit status of the signer. A caller uses it to find an ssh session
#: that did not get to the signer.
EXIT_SIGNED = 0
EXIT_REFUSED = 1


class SignDone(wire.Response):
    kind: Literal["sign-done"] = "sign-done"
    #: The commit of the reference, as the signer resolved it.
    commit: wire.CommitId
    toplevel: wire.StorePath
    #: The keys that signed the path, oldest first. There are two during a
    #: key rotation.
    key_names: tuple[str, ...]


class Failure(wire.Response):
    """The answer when the signer refuses the request."""

    kind: Literal["failure"] = "failure"
    error: str


Response = Annotated[Failure | SignDone, pydantic.Discriminator("kind")]
_RESPONSE_ADAPTER: pydantic.TypeAdapter[Response] = pydantic.TypeAdapter(
    Response
)


def decode_response(line: bytes) -> Response:
    return wire.decode(_RESPONSE_ADAPTER, line)
