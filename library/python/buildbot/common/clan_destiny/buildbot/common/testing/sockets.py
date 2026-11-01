# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Connected socket pairs, and a function that sends a request to a handler."""

import contextlib
import io
import socket
from collections.abc import Iterator
from typing import Any


@contextlib.contextmanager
def connected() -> Iterator[tuple[socket.socket, socket.socket]]:
    """Yield the two ends of a connected `AF_UNIX` stream pair.

    The two ends close on exit. When the far end closes, a handler that
    reads gets the end of the stream and does not hang.
    """
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with ours, theirs:
        yield ours, theirs


@contextlib.contextmanager
def pair() -> Iterator[socket.socket]:
    """Yield one end of a connected pair, for a test that sends no data."""
    with connected() as (ours, _):
        yield ours


def drive(
    handler_cls: type[Any],
    frame: bytes,
    *,
    wfile: io.BytesIO | None = None,
    **attrs: object,
) -> bytes:
    """Send `frame` to a handler of `handler_cls` and return what it wrote.

    The function sends `frame` on a socket, then shuts down the write side.

    Args:
        handler_cls: A `socketserver` request handler class.
        frame: The bytes to send to the handler.
        wfile: The buffer that receives the output of the handler.
        **attrs: The attributes to set on the handler before it runs.

    The function does not call `__init__`, because the `socketserver`
    `__init__` serves the connection. Thus, a handler `__init__` of its own
    does not run here. `handler_cls.__new__` does not type check against
    `type[Any]`, thus the function uses `object.__new__`.
    """
    handler = object.__new__(handler_cls)
    for name, value in attrs.items():
        setattr(handler, name, value)
    written = io.BytesIO() if wfile is None else wfile
    with connected() as (ours, theirs):
        handler.connection = ours
        handler.wfile = written
        theirs.sendall(frame)
        theirs.shutdown(socket.SHUT_WR)
        handler.handle()
    return written.getvalue()
