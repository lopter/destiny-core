# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A small, synchronous QMP (QEMU Machine Protocol) client.

QMP is a line-delimited JSON protocol spoken over the VM's QMP unix socket
(`-qmp unix:.../qmp.sock,server,nowait` in the etke-cc unit). The framing is
documented in the QEMU tree at `docs/interop/qmp-spec.rst`: the server greets
with a `{"QMP": {...}}` banner, the client enables commands with
`qmp_capabilities`, every command gets exactly one `{"return": ...}` or
`{"error": ...}` reply, and asynchronous `{"event": ...}` messages may be
interleaved at any time.

Only what the snapshot/commit lifecycle needs is implemented. Everything fails
closed and loud: a missing socket, a closed connection, or a QMP `error` reply
raises `QMPError` rather than returning a partial result, so a hook never
proceeds against an inconsistent VM.
"""

import json
import socket

from collections.abc import Iterator
from types import TracebackType
from typing import Any, Self


# QMP replies and events are newline-terminated JSON objects (qmp-spec.rst).
_ENCODING = "utf-8"


class QMPError(Exception):
    """Any QMP-level failure: connection loss, protocol violation, or an
    `{"error": ...}` reply from QEMU. Carries the QMP error class when the
    failure came from an error reply so callers can branch on it."""

    def __init__(self, message: str, *, qmp_class: str | None = None) -> None:
        super().__init__(message)
        self.qmp_class = qmp_class


def _format_error_reply(reply: dict[str, Any]) -> tuple[str, str | None]:
    """Turn a QMP `{"error": {"class": ..., "desc": ...}}` object into a
    (human message, class) pair. Tolerates a malformed error object."""
    err = reply.get("error")
    if not isinstance(err, dict):
        return f"malformed QMP error reply: {reply!r}", None
    qmp_class = err.get("class")
    desc = err.get("desc", "")
    klass = qmp_class if isinstance(qmp_class, str) else None
    return f"QMP command failed ({klass}): {desc}", klass


class QMPClient:
    """A blocking QMP client over a unix-domain socket.

    Usage::

        with QMPClient(Path("/run/qemu-etke-cc/qmp.sock")) as qmp:
            qmp.execute("query-status")

    The context manager performs the capabilities handshake on entry and
    closes the socket on exit. `execute` blocks until the matching
    command reply arrives, buffering any `event` objects seen meanwhile so
    `wait_for_event` can consume them.
    """

    def __init__(self, path: str, *, timeout: float = 30.0) -> None:
        self._path = path
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        # Events seen while waiting for a command reply are stashed here in
        # arrival order so a later wait_for_event() does not miss them.
        self._pending_events: list[dict[str, Any]] = []

    # ---- connection lifecycle -------------------------------------------

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def connect(self) -> None:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self._timeout)
            sock.connect(self._path)
        except OSError as ex:
            raise QMPError(
                f"cannot connect to QMP socket {self._path}: {ex}"
            ) from ex
        self._sock = sock
        # Consume the greeting banner, then enable command execution.
        greeting = self._recv_json()
        if "QMP" not in greeting:
            raise QMPError(f"unexpected QMP greeting: {greeting!r}")
        self.execute("qmp_capabilities")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    # ---- wire I/O (the only place that touches the socket) --------------

    def _recv_json(self) -> dict[str, Any]:
        """Read one newline-delimited JSON object from the socket."""
        assert self._sock is not None
        while b"\n" not in self._buf:
            try:
                chunk = self._sock.recv(4096)
            except OSError as ex:
                raise QMPError(f"QMP socket read failed: {ex}") from ex
            if not chunk:
                raise QMPError("QMP connection closed unexpectedly")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        try:
            obj = json.loads(line.decode(_ENCODING))
        except (ValueError, UnicodeDecodeError) as ex:
            raise QMPError(f"undecodable QMP message: {line!r}") from ex
        if not isinstance(obj, dict):
            raise QMPError(f"QMP message is not an object: {obj!r}")
        return obj

    def _send_json(self, obj: dict[str, Any]) -> None:
        assert self._sock is not None
        data = (json.dumps(obj, separators=(",", ":")) + "\r\n").encode(
            _ENCODING
        )
        try:
            self._sock.sendall(data)
        except OSError as ex:
            raise QMPError(f"QMP socket write failed: {ex}") from ex

    # ---- command / event API --------------------------------------------

    def execute(
        self,
        command: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        """Run a QMP command and return its `return` value.

        Raises `QMPError` on an `error` reply or any protocol problem.
        `event` objects arriving before the reply are buffered (not dropped).
        """
        request: dict[str, Any] = {"execute": command}
        if arguments:
            request["arguments"] = arguments
        self._send_json(request)
        while True:
            reply = self._recv_json()
            if "event" in reply:
                self._pending_events.append(reply)
                continue
            if "error" in reply:
                message, qmp_class = _format_error_reply(reply)
                raise QMPError(message, qmp_class=qmp_class)
            if "return" in reply:
                return reply["return"]
            raise QMPError(f"unexpected QMP reply: {reply!r}")

    def _drain_pending(self, name: str) -> dict[str, Any] | None:
        for i, event in enumerate(self._pending_events):
            if event.get("event") == name:
                return self._pending_events.pop(i)
        return None

    def wait_for_event(self, name: str) -> dict[str, Any]:
        """Block until a `{"event": name, ...}` arrives, returning it.

        Buffered events (seen during a prior `execute`) are checked first.
        Raises `QMPError` if the connection drops first.
        """
        buffered = self._drain_pending(name)
        if buffered is not None:
            return buffered
        while True:
            message = self._recv_json()
            if message.get("event") == name:
                return message
            if "event" in message:
                # An unrelated event; keep it in case a later call wants it.
                self._pending_events.append(message)


def iter_block_devices(query_block_return: Any) -> Iterator[dict[str, Any]]:
    """Yield the device dicts from a `query-block` return value, tolerating
    a shape that is not a list (fail-closed callers treat empty as 'unknown').
    """
    if isinstance(query_block_return, list):
        for device in query_block_return:
            if isinstance(device, dict):
                yield device
