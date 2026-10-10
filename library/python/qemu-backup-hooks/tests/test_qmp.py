# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the QMP client's pure protocol logic.

The socket itself is replaced by an in-memory fake so the command/reply/event
framing, error mapping, and event buffering are exercised without a VM.
"""

import json

import pytest

from clan_destiny.qemu_backup_hooks import qmp


class _FakeSocket:
    """A minimal stand-in for socket.socket over which we script the bytes the
    server would send. `sent` records what the client wrote."""

    def __init__(self, server_messages: list[dict[str, object]]) -> None:
        blob = "".join(json.dumps(m) + "\n" for m in server_messages).encode(
            "utf-8"
        )
        self._to_read = blob
        self.sent: list[bytes] = []
        self.closed = False

    def recv(self, _n: int) -> bytes:
        if not self._to_read:
            return b""
        chunk, self._to_read = self._to_read[:4096], self._to_read[4096:]
        return chunk

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def close(self) -> None:
        self.closed = True

    def settimeout(self, _t: float) -> None:
        pass


def _client_with(messages: list[dict[str, object]]) -> qmp.QMPClient:
    client = qmp.QMPClient("/unused")
    client._sock = _FakeSocket(messages)  # type: ignore[assignment]
    return client


def test_execute_returns_value() -> None:
    client = _client_with([{"return": {"running": True}}])
    assert client.execute("query-status") == {"running": True}
    sock = client._sock
    assert sock is not None
    sent = json.loads(sock.sent[0])  # type: ignore[attr-defined]
    assert sent == {"execute": "query-status"}


def test_execute_with_arguments_serializes_them() -> None:
    client = _client_with([{"return": {}}])
    client.execute("blockdev-snapshot-sync", {"device": "virtio0"})
    sock = client._sock
    assert sock is not None
    sent = json.loads(sock.sent[0])  # type: ignore[attr-defined]
    assert sent == {
        "execute": "blockdev-snapshot-sync",
        "arguments": {"device": "virtio0"},
    }


def test_error_reply_raises_with_class() -> None:
    client = _client_with(
        [{"error": {"class": "GenericError", "desc": "boom"}}]
    )
    with pytest.raises(qmp.QMPError) as ei:
        client.execute("block-commit")
    assert ei.value.qmp_class == "GenericError"
    assert "boom" in str(ei.value)


def test_events_before_reply_are_buffered_then_consumed() -> None:
    client = _client_with(
        [
            {"event": "BLOCK_JOB_READY", "data": {"device": "j"}},
            {"return": {}},
        ]
    )
    # The command reply comes after an event; execute must skip+buffer it.
    assert client.execute("block-job-complete", {"device": "j"}) == {}
    ev = client.wait_for_event("BLOCK_JOB_READY")
    assert ev["data"] == {"device": "j"}


def test_closed_connection_raises() -> None:
    client = _client_with([])  # server sends nothing
    with pytest.raises(qmp.QMPError, match="closed unexpectedly"):
        client.execute("query-status")


def test_unparseable_message_raises() -> None:
    client = qmp.QMPClient("/unused")

    class _BadSock:
        def recv(self, _n: int) -> bytes:
            return b"not json\n"

        def sendall(self, _data: bytes) -> None:
            pass

        def settimeout(self, _t: float) -> None:
            pass

    client._sock = _BadSock()  # type: ignore[assignment]
    with pytest.raises(qmp.QMPError, match="undecodable"):
        client.execute("query-status")


def test_iter_block_devices_tolerates_non_list() -> None:
    assert list(qmp.iter_block_devices(None)) == []
    assert list(qmp.iter_block_devices("oops")) == []
    devs = [{"device": "a"}, "bad", {"device": "b"}]
    assert list(qmp.iter_block_devices(devs)) == [
        {"device": "a"},
        {"device": "b"},
    ]
