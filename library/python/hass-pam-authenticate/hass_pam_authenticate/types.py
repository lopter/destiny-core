# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The types of the client and the server.

A message between them is one netstring that holds a JSON object. The
server checks each request again, because it can read the shadow
database and the client cannot.
"""

import dataclasses
import json
import re
from pathlib import Path
from typing import NamedTuple, Self

from clan_destiny.common import netstrings

#: The rule of NixOS for `users.users.<name>.name`.
USERNAME_RE = re.compile(r"[a-zA-Z0-9_.][a-zA-Z0-9_.-]{0,30}")

#: `PAM_MAX_RESP_SIZE`, the largest password that pam_unix checks.
MAX_PASSWORD_BYTES = 512

#: JSON can encode one byte of the password in six bytes.
MAX_MESSAGE_BYTES = 4 * 1024


class MainOptions(NamedTuple):
    socket_name: str
    socket_path: Path


class InvalidMessage(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class AuthenticateRequest:
    username: str
    password: str = dataclasses.field(repr=False)

    def __post_init__(self) -> None:
        if not USERNAME_RE.fullmatch(self.username):
            raise InvalidMessage(
                f"the username has {len(self.username)} character(s) "
                f"and does not match `{USERNAME_RE.pattern}`."
            )
        try:
            password = self.password.encode()
        except UnicodeEncodeError as ex:
            msg = f"the password is not valid UTF-8 at character {ex.start}"
            raise InvalidMessage(msg) from ex
        if not password:
            raise InvalidMessage("the password is empty")
        if b"\0" in password:
            # Only a request on the socket can have one: an environment
            # variable ends at its first NUL, and pam would stop at the NUL too.
            raise InvalidMessage("the password cannot contain NUL bytes")
        if len(password) > MAX_PASSWORD_BYTES:
            raise InvalidMessage(
                f"the password has {len(password)} bytes, past the "
                f"{MAX_PASSWORD_BYTES} that pam_unix checks"
            )

    @classmethod
    def from_frame(cls, frame: bytes) -> Self:
        """Decode the payload of a netstring.

        Raises:
            InvalidMessage: The payload is not a valid request.
        """
        try:
            message = json.loads(frame)
        except ValueError as ex:
            raise InvalidMessage(f"the message is not JSON: {ex}") from ex
        match message:
            case {"username": str(username), "password": str(password)}:
                return cls(username, password)
        raise InvalidMessage(
            "the message is not an object with the strings `username` "
            "and `password`"
        )

    def to_frame(self) -> bytes:
        """Return the request as one netstring."""
        payload = json.dumps(dataclasses.asdict(self)).encode()
        return netstrings.encode.one(payload)


class AuthenticateResponse(NamedTuple):
    ok: bool
    real_name: str
    local_only: bool

    @classmethod
    def denied(cls) -> Self:
        return cls(ok=False, real_name="", local_only=False)

    @classmethod
    def from_frame(cls, frame: bytes) -> Self:
        """Decode the payload of a netstring.

        Raises:
            InvalidMessage: The payload is not a valid response.
        """
        try:
            message = json.loads(frame)
        except ValueError as ex:
            raise InvalidMessage(f"the message is not JSON: {ex}") from ex
        match message:
            case {
                "ok": bool(ok),
                "real_name": str(real_name),
                "local_only": bool(local_only),
            }:
                return cls(ok, real_name, local_only)
        raise InvalidMessage(
            "the message is not an object with the booleans `ok` and "
            "`local_only`, and the string `real_name`"
        )

    def to_frame(self) -> bytes:
        """Return the response as one netstring."""
        payload = json.dumps(self._asdict()).encode()
        return netstrings.encode.one(payload)


class Session(netstrings.decode.IoSession):
    """The session that each side uses to read the one message it gets."""

    MAX_FRAME_SIZE = MAX_MESSAGE_BYTES
    MAX_BUFFERED_FRAMES = 1
