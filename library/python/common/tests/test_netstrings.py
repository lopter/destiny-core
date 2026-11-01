# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the netstrings encoder, the decoder and its limits.

The tests use no doubles and no sockets. An `IoSession` reads from a
closure over a list of byte strings.
"""

import contextlib
from collections.abc import Callable
from typing import NamedTuple

import pytest

from clan_destiny.common.netstrings import decode, encode, errors

#: A payload that holds the bytes a delimiter framing uses, and a newline.
DELIMITERS = b'{"error":"line one\nline two, then 3: four,"}'

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


class _Tight(decode.Session):
    """A session with a small frame limit."""

    MAX_FRAME_SIZE = 16


class _OneFrame(decode.Session):
    """A session with a buffer of one frame."""

    MAX_FRAME_SIZE = 16
    MAX_BUFFERED_FRAMES = 1


class _TightIo(decode.IoSession):
    """A reading session with a buffer smaller than one read."""

    MAX_FRAME_SIZE = 16
    MAX_BUFFERED_FRAMES = 1


def _one_frame_of(frame: int) -> type[decode.Session]:
    """Return a session class that holds one frame of this size.

    A `class` statement, because mypy types `type(...)` as a bare `type`.
    """

    class OneOf(decode.Session):
        MAX_FRAME_SIZE = frame
        MAX_BUFFERED_FRAMES = 1

    return OneOf


def _refuses(
    kind: type[Exception], reason: str
) -> pytest.RaisesExc[BaseException]:
    """Expect an exception of this class with this message."""
    return pytest.raises(kind, match=reason)


def _reader(*chunks: bytes) -> decode.ReadOnce:
    """Return one chunk for each read, and then the end of the stream."""
    queue = list(chunks)

    def read_once(size: int) -> bytes:
        return queue.pop(0) if queue else b""

    return read_once


class EncodeCase(NamedTuple):
    payload: bytes
    encoded: bytes


_ENCODED: dict[str, EncodeCase] = {
    # The two examples of the netstrings specification.
    "djb-hello": EncodeCase(
        payload=b"hello world!", encoded=b"12:hello world!,"
    ),
    "djb-empty": EncodeCase(payload=b"", encoded=b"0:,"),
    "one-byte": EncodeCase(payload=b"x", encoded=b"1:x,"),
    "ten-bytes": EncodeCase(payload=b"0123456789", encoded=b"10:0123456789,"),
    "holds-delimiters": EncodeCase(
        payload=DELIMITERS,
        encoded=b"%d:%s," % (len(DELIMITERS), DELIMITERS),
    ),
}


@pytest.mark.parametrize(
    "payload, encoded", tuple(_ENCODED.values()), ids=tuple(_ENCODED)
)
def test_encodes_one(payload: bytes, encoded: bytes) -> None:
    assert encode.one(payload) == encoded


@pytest.mark.parametrize(
    "payload, encoded", tuple(_ENCODED.values()), ids=tuple(_ENCODED)
)
def test_round_trips(payload: bytes, encoded: bytes) -> None:
    """A session decodes the frame that `encode.one` writes."""
    session = decode.Session()
    session.recv(encode.one(payload))
    assert session.decode_one() == decode.Result(decode.Status.OK, payload)


def test_encodes_all_lazily() -> None:
    """`encode.all` is a generator, and accepts any iterable."""
    frames = encode.all((b"a", b"", b"ccc"))
    assert next(frames) == b"1:a,"
    assert list(frames) == [b"0:,", b"3:ccc,"]


class AcceptCase(NamedTuple):
    #: The data of each `recv`, in sequence. Empty data ends the stream.
    fed: tuple[bytes, ...]
    payloads: tuple[bytes, ...]


_ACCEPTED: dict[str, AcceptCase] = {
    "one-frame": AcceptCase(
        fed=(b"12:hello world!,",), payloads=(b"hello world!",)
    ),
    "empty-frame": AcceptCase(fed=(b"0:,",), payloads=(b"",)),
    "three-in-one-read": AcceptCase(
        fed=(b"1:a,0:,3:ccc,",), payloads=(b"a", b"", b"ccc")
    ),
    "three-across-three-reads": AcceptCase(
        fed=(b"1:a,", b"0:,", b"3:ccc,"), payloads=(b"a", b"", b"ccc")
    ),
    "payload-holds-delimiters": AcceptCase(
        fed=(encode.one(DELIMITERS),), payloads=(DELIMITERS,)
    ),
    # This case fails if the end of the stream clears the buffer.
    "frame-then-eof": AcceptCase(fed=(b"1:x,", b""), payloads=(b"x",)),
    "frame-and-eof-in-one-read": AcceptCase(fed=(b"1:x,",), payloads=(b"x",)),
    "eof-only": AcceptCase(fed=(b"",), payloads=()),
}


@pytest.mark.parametrize(
    "fed, payloads", tuple(_ACCEPTED.values()), ids=tuple(_ACCEPTED)
)
def test_decodes_every_frame(
    fed: tuple[bytes, ...], payloads: tuple[bytes, ...]
) -> None:
    session = decode.Session()
    found: list[bytes] = []
    for chunk in fed:
        session.recv(chunk)
        found.extend(session.decode_all())
    assert tuple(found) == payloads


class RejectCase(NamedTuple):
    fed: tuple[bytes, ...]
    #: The class sets the limits.
    session: type[decode.Session]
    expected: ExpectedOutcome


_REJECTED: dict[str, RejectCase] = {
    "leading-zero": RejectCase(
        fed=(b"01:a,",),
        session=decode.Session,
        expected=_refuses(
            errors.InvalidFrame, "leading zero, which the protocol"
        ),
    ),
    "leading-zero-on-empty": RejectCase(
        fed=(b"00:,",),
        session=decode.Session,
        expected=_refuses(
            errors.InvalidFrame, "leading zero, which the protocol"
        ),
    ),
    "no-length": RejectCase(
        fed=(b":abc,",),
        session=decode.Session,
        expected=_refuses(errors.InvalidFrame, "declares no length"),
    ),
    # The session refuses this before a colon arrives.
    "not-a-digit": RejectCase(
        fed=(b"abc",),
        session=decode.Session,
        expected=_refuses(errors.InvalidFrame, "does not begin a netstring"),
    ),
    "not-a-digit-after-digits": RejectCase(
        fed=(b"1x:a,",),
        session=decode.Session,
        expected=_refuses(errors.InvalidFrame, "does not begin a netstring"),
    ),
    "missing-comma": RejectCase(
        fed=(b"1:ax",),
        session=decode.Session,
        expected=_refuses(
            errors.InvalidFrame, "rather than the comma that ends a frame"
        ),
    ),
    "truncated-payload": RejectCase(
        fed=(b"12:hello", b""),
        session=decode.Session,
        expected=_refuses(errors.InvalidFrame, "start of a frame"),
    ),
    "truncated-prefix": RejectCase(
        fed=(b"12", b""),
        session=decode.Session,
        expected=_refuses(errors.InvalidFrame, "start of a frame"),
    ),
    # The session refuses the prefix, and keeps no payload byte.
    "declared-over-bound": RejectCase(
        fed=(b"17:",),
        session=_Tight,
        expected=_refuses(errors.Overflow, "declares 17 bytes, past the"),
    ),
    "more-digits-than-any-length-needs": RejectCase(
        fed=(b"999",),
        session=_Tight,
        expected=_refuses(errors.Overflow, "digits names more than"),
    ),
    # The two frames are in one read. The test decodes between reads, thus
    # a second read would fit.
    "pipelined-into-a-one-frame-buffer": RejectCase(
        fed=(encode.one(b"x" * 14) + encode.one(b"x" * 14),),
        session=_OneFrame,
        expected=_refuses(errors.Overflow, "unparsed, past the"),
    ),
    "recv-after-the-stream-ended": RejectCase(
        fed=(b"", b"x"),
        session=decode.Session,
        expected=_refuses(errors.Closed, "already seen the end of its stream"),
    ),
}


@pytest.mark.parametrize(
    "fed, session_class, expected",
    tuple(_REJECTED.values()),
    ids=tuple(_REJECTED),
)
def test_refuses_what_is_not_a_netstring(
    fed: tuple[bytes, ...],
    session_class: type[decode.Session],
    expected: ExpectedOutcome,
) -> None:
    """The session refuses each case, in `recv` or in `decode_all`."""
    session = session_class()
    with expected:
        for chunk in fed:
            session.recv(chunk)
            list(session.decode_all())


class FiguresCase(NamedTuple):
    #: The test defines the class.
    define: Callable[[], object]
    expected: ExpectedOutcome


def _defines(**figures: int) -> Callable[[], object]:
    return lambda: type("Bad", (decode.Session,), figures)


def _defines_reading(**figures: int) -> Callable[[], object]:
    return lambda: type("BadIo", (decode.IoSession,), figures)


_FIGURES: dict[str, FiguresCase] = {
    "frame-of-zero": FiguresCase(
        define=_defines(MAX_FRAME_SIZE=0),
        expected=_refuses(ValueError, "nothing to decode"),
    ),
    "negative-frame": FiguresCase(
        define=_defines(MAX_FRAME_SIZE=-1),
        expected=_refuses(ValueError, "nothing to decode"),
    ),
    "no-whole-frame-buffered": FiguresCase(
        define=_defines(MAX_BUFFERED_FRAMES=0),
        expected=_refuses(ValueError, "could never decode one"),
    ),
    "negative-frames-buffered": FiguresCase(
        define=_defines(MAX_BUFFERED_FRAMES=-1),
        expected=_refuses(ValueError, "could never decode one"),
    ),
    "read-of-zero": FiguresCase(
        define=_defines_reading(MAX_READ_SIZE=0),
        expected=_refuses(ValueError, "asks for nothing"),
    ),
    "one-frame-is-enough": FiguresCase(
        define=_defines(MAX_FRAME_SIZE=1, MAX_BUFFERED_FRAMES=1),
        expected=contextlib.nullcontext(),
    ),
}


@pytest.mark.parametrize(
    "define, expected", tuple(_FIGURES.values()), ids=tuple(_FIGURES)
)
def test_refuses_figures_that_cannot_work(
    define: Callable[[], object], expected: ExpectedOutcome
) -> None:
    """The definition of a class with a bad limit raises."""
    with expected:
        define()


def test_the_buffer_is_a_whole_number_of_frames() -> None:
    """The buffer holds `MAX_BUFFERED_FRAMES` frames of the largest size."""
    assert decode.Session.max_buf_size() == 2 * (64 * 1024 + 5 + 2)
    assert _OneFrame.max_buf_size() == 16 + 2 + 2

    # Each size where the number of digits changes.
    for frame in (1, 9, 10, 99, 100, 999, 1000, 64 * 1024):
        one = _one_frame_of(frame)
        assert one.max_buf_size() >= len(encode.one(b"x" * frame))


def test_accepts_a_frame_of_exactly_the_bound() -> None:
    """The session decodes a frame of `MAX_FRAME_SIZE` bytes."""
    session = _Tight()
    session.recv(encode.one(b"x" * 16))
    assert session.decode_one().payload == b"x" * 16


_FRAME = encode.one(b'{"v":1,"op":"sign"}')
_PAYLOAD = b'{"v":1,"op":"sign"}'


@pytest.mark.parametrize("split", tuple(range(1, len(_FRAME))))
def test_decodes_across_every_split(split: int) -> None:
    """The session decodes a frame that arrives in two reads."""
    session = decode.Session()
    session.recv(_FRAME[:split])
    assert session.decode_one() == decode.Result(decode.Status.PENDING, None)
    session.recv(_FRAME[split:])
    assert session.decode_one().payload == _PAYLOAD


def test_decodes_one_byte_at_a_time() -> None:
    """The status is `PENDING` until the comma arrives."""
    session = decode.Session()
    for byte in _FRAME[:-1]:
        session.recv(bytes([byte]))
        assert session.decode_one().status is decode.Status.PENDING
    session.recv(_FRAME[-1:])
    assert session.decode_one() == decode.Result(decode.Status.OK, _PAYLOAD)


def test_reports_the_end_of_the_stream_once_it_is_drained() -> None:
    """The status is `CLOSED` only when the buffer is empty."""
    session = decode.Session()
    session.recv(b"1:a,1:b,")
    session.recv(b"")
    assert session.closed is True
    assert session.decode_one() == decode.Result(decode.Status.OK, b"a")
    assert session.decode_one() == decode.Result(decode.Status.OK, b"b")
    assert session.decode_one() == decode.Result(decode.Status.CLOSED, None)


def test_close_is_idempotent() -> None:
    session = decode.Session()
    session.recv(b"")
    session.close()
    session.close()
    assert session.closed is True


def test_decode_all_yields_what_it_decoded_before_it_raised() -> None:
    """`decode_all` yields the good frames before it raises."""
    session = decode.Session()
    session.recv(b"1:a,1:bx")
    frames = session.decode_all()

    assert next(frames) == b"a"
    with pytest.raises(errors.InvalidFrame):
        next(frames)


_THREE = tuple(encode.one(t) for t in (b"one", b"two", b"three"))
_WHOLE = b"".join(_THREE)
_TEXTS = [b"one", b"two", b"three"]


def test_reads_frames_from_one_chunk() -> None:
    session = decode.IoSession(_reader(_WHOLE))
    assert list(session.read_frames()) == _TEXTS
    assert session.closed is True


def test_reads_frames_from_one_chunk_each() -> None:
    session = decode.IoSession(_reader(*_THREE))
    assert list(session.read_frames()) == _TEXTS


def test_reads_frames_one_byte_at_a_time() -> None:
    chunks = [bytes([b]) for b in _WHOLE]
    session = decode.IoSession(_reader(*chunks))
    assert list(session.read_frames()) == _TEXTS


@pytest.mark.parametrize("split", tuple(range(1, len(_WHOLE))))
def test_reads_frames_split_at_every_boundary(split: int) -> None:
    session = decode.IoSession(_reader(_WHOLE[:split], _WHOLE[split:]))
    assert list(session.read_frames()) == _TEXTS


def test_reads_a_frame_that_arrives_with_the_end() -> None:
    """`read_frames` decodes the buffer before it tests for the end."""
    session = decode.IoSession(_reader(encode.one(b"x"), b""))
    assert list(session.read_frames()) == [b"x"]


def test_reads_nothing_from_a_stream_that_carried_nothing() -> None:
    assert list(decode.IoSession(_reader()).read_frames()) == []


def test_a_truncated_tail_raises_after_the_frames_before_it() -> None:
    session = decode.IoSession(_reader(_WHOLE[:-3]))
    frames = session.read_frames()

    assert [next(frames), next(frames)] == [b"one", b"two"]
    with pytest.raises(errors.InvalidFrame, match="start of a frame"):
        next(frames)


def test_read_one_takes_the_first_frame_and_leaves_the_rest() -> None:
    assert decode.IoSession(_reader(_WHOLE)).read_one() == b"one"


def test_read_one_joins_the_reads_one_frame_needs() -> None:
    assert decode.IoSession(_reader(b"3:o", b"ne,")).read_one() == b"one"


def test_read_one_reports_a_stream_that_carried_nothing() -> None:
    """`read_one` returns None when the peer closes without a frame."""
    assert decode.IoSession(_reader()).read_one() is None


def test_the_read_never_asks_for_more_than_the_buffer_holds() -> None:
    """A read asks for `read_size()` bytes, not `MAX_READ_SIZE` bytes."""
    asked: list[int] = []

    def watch(size: int) -> bytes:
        asked.append(size)
        return b""

    assert _TightIo.max_buf_size() < decode.IoSession.MAX_READ_SIZE
    _TightIo(watch).read_one()
    assert asked == [_TightIo.max_buf_size()]

    asked.clear()
    decode.IoSession(watch).read_one()
    assert asked == [decode.IoSession.MAX_READ_SIZE]


def test_a_reading_session_keeps_its_bounds() -> None:
    session = _TightIo(_reader(b"17:"))
    with pytest.raises(errors.Overflow, match="declares 17 bytes"):
        session.read_one()
