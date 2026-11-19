# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `wire`: the two framings, the limits and the clamps.

The tests use their own message types. `test_netstrings.py` tests the
netstring framing itself.
"""

import contextlib
import json
import re
import socket
from collections.abc import Iterator
from typing import Literal

import pydantic
import pytest
from clan_destiny.common import netstrings

from clan_destiny.buildbot.common import wire


class _Message(wire.Response):
    """A response that is not from a protocol."""

    kind: Literal["test"] = "test"
    text: str


_ADAPTER: pydantic.TypeAdapter[_Message] = pydantic.TypeAdapter(_Message)


def test_both_framings_carry_the_same_payload() -> None:
    message = _Message(text="line one\nline two, then 3: four,")
    payload = message.model_dump_json().encode()

    assert message.to_frame() == netstrings.encode.one(payload)
    assert message.to_line() == payload + b"\n"


def test_a_line_survives_a_payload_that_holds_a_newline() -> None:
    """The encoder escapes a newline in a field."""
    line = _Message(text="one\ntwo").to_line()

    assert line.count(b"\n") == 1
    assert _ADAPTER.validate_json(line).text == "one\ntwo"


class _Order(wire.Request):
    """A request that is not from a protocol."""

    op: Literal["test"] = "test"


_ORDER: pydantic.TypeAdapter[_Order] = pydantic.TypeAdapter(_Order)


def test_a_request_refuses_a_field_the_service_would_not_honour() -> None:
    """An unknown field in a request causes a `wire.DecodeError`."""
    with pytest.raises(wire.DecodeError):
        wire.decode(_ORDER, b'{"v":1,"op":"test","commit":"a"}')


def test_a_response_ignores_a_field_its_reader_does_not_know() -> None:
    """A reader that is older than the service reads the fields it knows."""
    message = wire.decode(_ADAPTER, b'{"kind":"test","text":"x","later":1}')
    assert message.text == "x"


def test_each_direction_declares_one_byte_count() -> None:
    """The buffer size of each session follows from the byte count."""
    assert wire.RequestSession.MAX_FRAME_SIZE == wire.MAX_REQUEST_BYTES
    assert wire.RequestSession.MAX_BUFFERED_FRAMES == 1
    assert wire.RequestSession.max_buf_size() == len(
        netstrings.encode.one(b"x" * wire.MAX_REQUEST_BYTES)
    )

    assert wire.ResponseSession.MAX_FRAME_SIZE == wire.MAX_RESPONSE_BYTES
    assert wire.ResponseSession.MAX_BUFFERED_FRAMES == 2
    assert wire.ResponseSession.max_buf_size() == 2 * len(
        netstrings.encode.one(b"x" * wire.MAX_RESPONSE_BYTES)
    )


def test_a_request_is_read_in_reads_it_can_keep() -> None:
    """A request session does not read more than its buffer holds."""
    assert wire.RequestSession.read_size() == (
        wire.RequestSession.max_buf_size()
    )
    assert wire.RequestSession.read_size() < (
        netstrings.decode.IoSession.MAX_READ_SIZE
    )
    assert wire.ResponseSession.read_size() == (
        netstrings.decode.IoSession.MAX_READ_SIZE
    )


def test_the_response_bound_covers_a_clamped_error() -> None:
    """The longest clamped error fits in `MAX_RESPONSE_BYTES`."""
    worst = _Message(text=wire.clamp_error("\x01" * 64 * 1024))

    assert len(worst.to_frame()) <= wire.MAX_RESPONSE_BYTES


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("\x01" * 64 * 1024, id="all-control-characters"),
        pytest.param("boom: " + "a" * 64 * 1024, id="plain-ascii"),
        pytest.param("é" * 64 * 1024, id="multi-byte"),
        pytest.param('"\\' * 32 * 1024, id="escaped-pairs"),
        pytest.param("line\n" * 16 * 1024, id="newlines"),
    ],
)
def test_a_clamped_error_fits_one_line(text: str) -> None:
    """A clamped error of each shape fits in `MAX_LINE_BYTES`."""
    message = _Message(text=wire.clamp_error(text))

    assert message.line_fits()
    assert len(message.to_line()) <= wire.MAX_LINE_BYTES


def test_a_clamped_error_keeps_its_start_and_its_end() -> None:
    """A clamped error has a note between its start and its end."""
    text = "start " + "\x01" * 64 * 1024 + " end"

    clamped = wire.clamp_error(text)

    note = re.search(_note(r"(\d+)").replace("[", r"\["), clamped)
    assert note is not None
    assert clamped.startswith("start \x01")
    assert clamped.endswith("\x01 end")
    assert len(clamped) - len(note[0]) == len(text) - int(note[1])


def _note(removed: object) -> str:
    return f"\n[{removed} characters removed, see the service's log]\n"


@pytest.mark.parametrize(
    ("text", "budget", "clamped"),
    [
        pytest.param("x" * 100, 40, "x" * 40, id="no-room-for-the-note"),
        pytest.param("x" * 100, 51, _note(100), id="room-for-the-note-only"),
        pytest.param(
            "x" * 100, 53, "x" + _note(98) + "x", id="room-for-two-characters"
        ),
        pytest.param("\x01" * 100, 56, _note(100), id="no-room-for-one-escape"),
        pytest.param("x" * 100, 0, "", id="no-room"),
    ],
)
def test_a_small_budget_gives_a_text_that_fits(
    text: str, budget: int, clamped: str
) -> None:
    """A budget that cannot hold the note and one character still ends."""
    assert wire.clamp_error(text, budget) == clamped
    assert len(json.dumps(clamped).encode()) - len(b'""') <= budget


@contextlib.contextmanager
def _streamed(raw: bytes) -> Iterator[socket.socket]:
    """Yield a socket that holds `raw`, with the write end shut down.

    Use only small payloads. Nothing reads the other end while the function
    sends, and the socket buffer is finite.
    """
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with ours, theirs:
        theirs.sendall(raw)
        theirs.shutdown(socket.SHUT_WR)
        yield ours


@pytest.fixture
def three_frames() -> tuple[bytes, ...]:
    return tuple(
        _Message(text=text).to_frame() for text in ("one", "two", "three")
    )


def test_reads_a_stream_off_a_real_socket(
    three_frames: tuple[bytes, ...],
) -> None:
    """A session reads frames with `socket.recv`, until the end of the stream."""
    with _streamed(b"".join(three_frames)) as sock:
        read = list(wire.ResponseSession(sock.recv).read_frames())

    assert [wire.decode(_ADAPTER, frame).text for frame in read] == [
        "one",
        "two",
        "three",
    ]


def test_reads_one_request_off_a_real_socket(
    three_frames: tuple[bytes, ...],
) -> None:
    with _streamed(b"".join(three_frames)) as sock:
        frame = wire.RequestSession(sock.recv).read_one()

    assert frame is not None
    assert wire.decode(_ADAPTER, frame).text == "one"


def test_reads_nothing_from_a_socket_that_carried_nothing() -> None:
    """A peer that connects and closes sends no request."""
    with _streamed(b"") as sock:
        assert wire.RequestSession(sock.recv).read_one() is None


@pytest.mark.parametrize("count", [0, 1, 10, 1000])
def test_clamped_items_fit_their_budget_whole(count: int) -> None:
    """The clamp keeps full items in the budget, then adds a note."""
    items = [f"problem {index}: \x01 " + "x" * 50 for index in range(count)]
    clamped = wire.clamp_items(items, 1024)

    encoded = len(json.dumps(list(clamped)).encode())
    assert encoded <= 1024
    if len(clamped) == count:
        assert list(clamped) == items
        return
    assert list(clamped[:-1]) == items[: len(clamped) - 1]
    assert clamped[-1].startswith(f"[{count - len(clamped) + 1} more")
