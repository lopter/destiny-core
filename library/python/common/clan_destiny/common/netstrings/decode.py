# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Decode netstrings.

`Session` decodes the bytes that a caller gives it, and does no I/O.
`IoSession` reads from a callable, and is the only class that blocks.
"""

import enum
from collections.abc import Callable, Iterator
from typing import ClassVar, NamedTuple

from . import errors

#: One read. It returns the bytes that it got, or empty bytes at the end of
#: the stream. `socket.recv` and `BufferedReader.read1` have this shape.
type ReadOnce = Callable[[int], bytes]

_COLON = b":"
#: An index into a `bytearray` gives an int.
_COMMA = ord(",")
_ZERO = ord("0")


class Status(enum.Enum):
    """The result of `Session.decode_one`."""

    #: No complete frame, and more data can arrive.
    PENDING = enum.auto()
    #: No complete frame, the stream ended, and the buffer is empty.
    CLOSED = enum.auto()
    #: The session decoded a frame and removed it from the buffer.
    OK = enum.auto()


class Result(NamedTuple):
    """A status, and the payload when the status is `OK`.

    The type does not tie `payload` to `status`. Use
    `Session.decode_all` if you do not need the status.
    """

    status: Status
    payload: bytes | None


class Session:
    """The netstrings state of one stream, in one direction.

    The class attributes set the limits. Subclass to change them.
    """

    #: The largest payload that the session decodes. The session compares
    #: it with the length that a frame declares, before it keeps the
    #: payload.
    MAX_FRAME_SIZE: ClassVar[int] = 64 * 1024

    #: The number of full frames that the buffer holds before it decodes
    #: them. This does not limit the number of frames in a stream.
    MAX_BUFFERED_FRAMES: ClassVar[int] = 2

    def __init__(self) -> None:
        self._buf = bytearray()
        self._closed = False

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Check the limits of a subclass when Python creates it.

        Raises:
            ValueError: A limit is not positive.
        """
        super().__init_subclass__(**kwargs)
        cls._check_bounds()

    @classmethod
    def _check_bounds(cls) -> None:
        """Make sure that each limit is positive.

        Raises:
            ValueError: A limit is not positive.
        """
        if cls.MAX_FRAME_SIZE < 1:
            raise ValueError(
                f"{cls.__name__}.MAX_FRAME_SIZE is {cls.MAX_FRAME_SIZE}, "
                "and a session that accepts no frame has nothing to "
                "decode"
            )
        if cls.MAX_BUFFERED_FRAMES < 1:
            raise ValueError(
                f"{cls.__name__}.MAX_BUFFERED_FRAMES is "
                f"{cls.MAX_BUFFERED_FRAMES}, and a session that cannot "
                "hold one whole frame could never decode one"
            )

    @classmethod
    def max_buf_size(cls) -> int:
        """Return the maximum number of bytes in the buffer."""
        return cls.MAX_BUFFERED_FRAMES * cls._frame_bytes()

    @classmethod
    def _frame_bytes(cls) -> int:
        """Return the size of a frame with the largest payload.

        The size includes the length prefix, the colon and the comma.
        """
        return cls.MAX_FRAME_SIZE + len(str(cls.MAX_FRAME_SIZE)) + 2

    @property
    def _max_digits(self) -> int:
        """Return the number of digits in the largest length."""
        return len(str(self.MAX_FRAME_SIZE))

    @property
    def closed(self) -> bool:
        """Return True if the stream ended.

        A closed session can still hold complete frames.
        """
        return self._closed

    def recv(self, data: bytes) -> None:
        """Add bytes to the buffer. Empty bytes close the session.

        Raises:
            errors.Closed: The session is closed.
            errors.Overflow: The buffer cannot hold the bytes.
        """
        if self._closed:
            raise errors.Closed(
                "this session has already seen the end of its stream, "
                f"so a further {len(data)} byte(s) cannot belong to it"
            )
        if not data:
            self.close()
            return
        if len(data) + len(self._buf) > self.max_buf_size():
            raise errors.Overflow(
                f"{len(data)} more byte(s) would leave "
                f"{len(data) + len(self._buf)} unparsed, past the "
                f"{self.max_buf_size()} this session holds; the frames "
                "already in the buffer have to be decoded first"
            )
        self._buf += data

    def close(self) -> None:
        """Record that no more data will arrive.

        You can call this more than one time. The session keeps its
        buffer, thus a frame that arrived before the end stays available.
        """
        self._closed = True

    def decode_all(self) -> Iterator[bytes]:
        """Yield each complete frame in the buffer.

        The iteration stops when no complete frame remains. Use `closed`
        to know if the stream ended.

        Raises:
            errors.InvalidFrame: The buffer does not hold a netstring, or
                the stream ended in a frame. The frames before it are
                yielded first.
            errors.Overflow: A frame declares a length larger than
                `MAX_FRAME_SIZE`.
        """
        while True:
            payload = self.decode_one().payload
            if payload is None:
                return
            yield payload

    def decode_one(self) -> Result:
        """Decode and remove the first frame, if it is complete.

        Raises:
            errors.InvalidFrame: The buffer does not hold a netstring, or
                the stream ended in a frame.
            errors.Overflow: The frame declares a length larger than
                `MAX_FRAME_SIZE`.
        """
        payload = self._take_frame()
        if payload is not None:
            return Result(Status.OK, payload)
        if not self._closed:
            return Result(Status.PENDING, None)
        if self._buf:
            raise errors.InvalidFrame(
                f"the stream ended with {len(self._buf)} byte(s) that "
                "are the start of a frame and not a whole one"
            )
        return Result(Status.CLOSED, None)

    def _take_frame(self) -> bytes | None:
        """Remove the first frame from the buffer and return its payload.

        Returns None if the frame is not complete.
        """
        colon = self._buf.find(_COLON)
        if colon == -1:
            # Check the digits that arrived, before the colon arrives.
            self._reject_bad_prefix(self._buf)
            return None
        size = self._frame_size(self._buf[:colon])
        end = colon + 1 + size
        if len(self._buf) <= end:
            return None
        if self._buf[end] != _COMMA:
            raise errors.InvalidFrame(
                f"the frame declares {size} byte(s), and what follows "
                f"them is {bytes(self._buf[end : end + 1])!r} rather "
                "than the comma that ends a frame"
            )
        payload = bytes(self._buf[colon + 1 : end])
        del self._buf[: end + 1]
        return payload

    def _frame_size(self, prefix: bytearray) -> int:
        """Return the length that a complete prefix declares."""
        self._reject_bad_prefix(prefix)
        if not prefix:
            raise errors.InvalidFrame(
                "the buffer begins with a colon, so this frame declares "
                "no length"
            )
        if prefix[0] == _ZERO and len(prefix) > 1:
            # Without this rule, `0:,` and `00:,` both encode the empty
            # payload.
            raise errors.InvalidFrame(
                f"the frame length {bytes(prefix)!r} has a leading "
                "zero, which the protocol prohibits"
            )
        size = int(prefix)
        if size > self.MAX_FRAME_SIZE:
            raise errors.Overflow(
                f"the frame declares {size} bytes, past the "
                f"{self.MAX_FRAME_SIZE} this session accepts; it is "
                "refused on its length alone, with none of it buffered"
            )
        return size

    def _reject_bad_prefix(self, candidate: bytearray) -> None:
        """Refuse a full or partial prefix that is not a valid length."""
        if candidate and not candidate.isdigit():
            raise errors.InvalidFrame(
                f"{bytes(candidate[:16])!r} does not begin a netstring: "
                "a frame opens with the ASCII decimal length of its "
                "payload"
            )
        if len(candidate) > self._max_digits:
            raise errors.Overflow(
                f"a length of {len(candidate)} digits names more than "
                f"the {self.MAX_FRAME_SIZE} bytes this session "
                f"accepts, which needs at most {self._max_digits}"
            )


# `__init_subclass__` does not run for the class that defines it.
Session._check_bounds()


class IoSession(Session):
    """A session that reads from a callable. Its read methods block.

    Do not add a constructor with default limits. Mypy does not compare a
    `cls(...)` call with the `__init__` of a subclass.
    """

    #: The maximum size of one read. A class with a smaller buffer reads
    #: the size of its buffer.
    MAX_READ_SIZE: ClassVar[int] = 64 * 1024

    def __init__(self, read_once: ReadOnce) -> None:
        super().__init__()
        self._read_once = read_once

    @classmethod
    def _check_bounds(cls) -> None:
        super()._check_bounds()
        if cls.MAX_READ_SIZE < 1:
            raise ValueError(
                f"{cls.__name__}.MAX_READ_SIZE is {cls.MAX_READ_SIZE}, "
                "and a read that asks for nothing would report the end "
                "of every stream"
            )

    @classmethod
    def read_size(cls) -> int:
        """Return the size of one read.

        The size is never more than the buffer holds.
        """
        return min(cls.MAX_READ_SIZE, cls.max_buf_size())

    def read_frames(self) -> Iterator[bytes]:
        """Read, and yield each frame, until the stream ends.

        This method blocks.

        Raises:
            errors.InvalidFrame: The stream does not hold netstrings, or
                it ended in a frame.
            errors.Overflow: A frame is larger than the session accepts.
        """
        # Decode before the test for the end, or the last frame of the
        # stream is lost. Test before the read, or a frame in the buffer
        # waits for more data.
        while True:
            yield from self.decode_all()
            if self.closed:
                return
            self.recv(self._read_once(self.read_size()))

    def read_one(self) -> bytes | None:
        """Read and return the first frame.

        This method blocks. It returns None if the stream contains no
        frame. It ignores the data after the first frame.

        Raises:
            errors.InvalidFrame: The stream does not start with a
                netstring.
            errors.Overflow: The frame is larger than the session accepts.
        """
        return next(self.read_frames(), None)
