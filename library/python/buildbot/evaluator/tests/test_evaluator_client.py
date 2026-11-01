# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests of the client deadline, which applies to the full response."""

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from clan_destiny.buildbot.common.protocol import evaluator as protocol

from clan_destiny.buildbot.evaluator import client

COMMIT = "a" * 40
MACHINE = "nsrv-aaa-shared"
SOURCE = f"/nix/store/{'1' * 32}-source"


def _record() -> protocol.JobRecord:
    return protocol.JobRecord(
        commit=COMMIT,
        source_path=SOURCE,
        machine=MACHINE,
        drv_path=f"/nix/store/{'2' * 32}-system.drv",
        out_path=f"/nix/store/{'0' * 32}-system",
        vars=protocol.VarsVerdict(),
    )


@pytest.fixture
def quiet_evaluator(tmp_path: Path) -> Iterator[Path]:
    """An evaluator that writes a record every 0.1 s and never finishes."""
    path = tmp_path / "sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    stop = threading.Event()

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            while not stop.is_set():
                try:
                    connection.sendall(_record().to_frame())
                except OSError:
                    return
                time.sleep(0.1)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=5)


def test_a_steady_trickle_still_meets_the_deadline(
    quiet_evaluator: Path,
) -> None:
    started = time.monotonic()
    received: list[protocol.Response] = []
    answer = client.Client(quiet_evaluator, timeout=0.5).evaluate(
        "refs/heads/wip", (MACHINE,)
    )
    with pytest.raises(client.Error, match="did not finish within"):
        received.extend(answer)

    assert received
    assert time.monotonic() - started < 3
