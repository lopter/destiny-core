# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The parts that the messages of the evaluator and the signer share.

A request refuses an unknown field, because it comes from the untrusted
side. A response ignores an unknown field, because the two ends can run
different revisions during a deployment. A field that a revision adds
must have a safe default.

A message is one netstring on a socket, and one JSON line on a standard
stream (an ssh session or a build log).
"""

import json
from collections.abc import Sequence
from typing import Annotated, Literal

import pydantic
from clan_destiny.common import netstrings

# Without the annotation, mypy infers int, and `v: Literal[1] = ...` fails.
PROTOCOL_VERSION: Literal[1] = 1

#: The largest request. An `evaluate` request for more than 100 machines
#: with the longest names fits.
MAX_REQUEST_BYTES = 8 * 1024

#: The largest response on a socket.
MAX_RESPONSE_BYTES = 64 * 1024

# A loose match for a Nix store path. Nix does the full parse.
StorePath = Annotated[
    str,
    pydantic.StringConstraints(pattern=r"^/nix/store/[a-z0-9]{32}-[^\s/]+$"),
]
# Only a full reference name. A short name makes the policy rules ambiguous.
RefName = Annotated[
    str,
    pydantic.StringConstraints(pattern=r"^refs/heads/[A-Za-z0-9._/-]{1,200}$"),
]
#: The evaluator puts this name into a Nix expression. The pattern, and not
#: a quoting rule, makes that safe.
MachineName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,63}$")
]
CommitId = Annotated[str, pydantic.StringConstraints(pattern=r"^[0-9a-f]{40}$")]


#: The largest line, newline included. The buildbot log reader cuts a longer
#: line into parts that do not decode (`MAX_LINELENGTH` in
#: `buildbot/util/lineboundaries.py`). Buildbot has no setting to change it.
MAX_LINE_BYTES = 4 * 1024

#: The largest encoded error text in a line. The 512 bytes are for the other
#: fields of the message.
MAX_ERROR_BYTES = MAX_LINE_BYTES - 512 - len(b"\n")

#: The largest error text in a message. The service log keeps the full text.
MAX_ERROR_CHARS = MAX_ERROR_BYTES


class DecodeError(Exception):
    """A message is not valid, or it has a field that the reader refuses."""


def clamp_error(text: str, budget: int = MAX_ERROR_BYTES) -> str:
    """Return `text`, cut so that its JSON encoding fits in `budget` bytes.

    A cut text keeps its start and its end, because the cause of a Nix
    error is in its last lines. A note between the two parts gives the
    number of removed characters. If `budget` cannot hold the note, the
    result is a start of the text without a note. The function counts
    encoded bytes, because JSON encodes a control character in six bytes.
    """
    if _encoded_len(text) <= budget:
        return text
    note = "\n[{} characters removed, see the service's log]\n"
    room = budget - _encoded_len(note.format(len(text)))
    if room < 0:
        return _keep_start(text, budget)
    start = _keep_start(text, room // 2)
    rest = text[len(start) :]
    end = _keep_end(rest, room - _encoded_len(start))
    return start + note.format(len(rest) - len(end)) + end


def _keep_start(text: str, budget: int) -> str:
    """Return a start of `text` whose JSON encoding fits in `budget` bytes.

    The result can be empty.
    """
    kept = text
    while kept and _encoded_len(kept) > budget:
        kept = kept[: len(kept) - _cut_step(kept, budget)]
    return kept


def _keep_end(text: str, budget: int) -> str:
    """Return an end of `text` whose JSON encoding fits in `budget` bytes.

    The result can be empty.
    """
    kept = text
    while kept and _encoded_len(kept) > budget:
        kept = kept[_cut_step(kept, budget) :]
    return kept


def _cut_step(text: str, budget: int) -> int:
    """Return the number of characters to remove from `text` in one step.

    A step of one character makes a long text need many steps.
    """
    over = _encoded_len(text) - budget
    return max(1, over // 6)


def clamp_items(items: Sequence[str], budget: int) -> tuple[str, ...]:
    """Return the first items whose JSON encoding fits in `budget` bytes.

    If items do not fit, the last item is a note that counts them. The
    note is in the budget. The function does not cut an item, because a
    part of an item can have a different meaning.
    """
    kept: list[str] = []
    used = 0
    for index, item in enumerate(items):
        cost = _encoded_len(item) + len(b'"",')
        rest = len(items) - index - 1
        note = _encoded_len(_more(rest)) + len(b'"",') if rest else 0
        if used + cost + note > budget:
            break
        kept.append(item)
        used += cost
    if len(kept) < len(items):
        kept.append(_more(len(items) - len(kept)))
    return tuple(kept)


def _more(count: int) -> str:
    return f"[{count} more, see the service's log]"


def _encoded_len(text: str) -> int:
    """Return the size of `text` as a JSON string, without the quotes."""
    return len(json.dumps(text).encode()) - len(b'""')


class Request(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = PROTOCOL_VERSION

    def to_frame(self) -> bytes:
        """Return the message as one netstring, for a socket."""
        return netstrings.encode.one(self.model_dump_json().encode())

    def to_line(self) -> bytes:
        """Return the message as one line, for the input of an ssh session."""
        return self.model_dump_json().encode() + b"\n"


class Response(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    def to_frame(self) -> bytes:
        """Return the message as one netstring, for a socket."""
        return netstrings.encode.one(self.model_dump_json().encode())

    def line_fits(self) -> bool:
        """Return True if the line is not longer than `MAX_LINE_BYTES`.

        The tests use this. A response that does not fit is a bug in a limit.
        """
        return len(self.to_line()) <= MAX_LINE_BYTES

    def to_line(self) -> bytes:
        """Return the message as one line, for the output of a command.

        JSON escapes a newline in a string, thus a field cannot end the line.
        """
        return self.model_dump_json().encode() + b"\n"


def decode[T](adapter: pydantic.TypeAdapter[T], frame: bytes) -> T:
    """Decode `frame` with `adapter`.

    The function does not check the size. The session that read the frame
    did that.

    Raises:
        DecodeError: The frame is not a valid message.
    """
    try:
        return adapter.validate_json(frame)
    except pydantic.ValidationError as ex:
        raise DecodeError(str(ex)) from ex


class RequestSession(netstrings.decode.IoSession):
    """The session that a server uses to read its one request."""

    MAX_FRAME_SIZE = MAX_REQUEST_BYTES
    MAX_BUFFERED_FRAMES = 1


class ResponseSession(netstrings.decode.IoSession):
    """The session that a client uses to read the responses.

    The evaluator sends one response for each machine, thus one read can
    get more than one frame.
    """

    MAX_FRAME_SIZE = MAX_RESPONSE_BYTES
    MAX_BUFFERED_FRAMES = 2
