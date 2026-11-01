# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A blocking client of the evaluator unix socket.

The client runs on the build host in the `eval-jobs` program. Do not use
it in the orchestrator: the `run` body of a build step runs on the
orchestrator, and the socket is only on the build host.
"""

import socket
import time
from collections.abc import Iterator
from pathlib import Path

from clan_destiny.buildbot.common import wire
from clan_destiny.buildbot.common.protocol import evaluator as protocol
from clan_destiny.common import netstrings


class Error(Exception):
    """The evaluator refused, or could not be reached."""


class Client:
    """A client of the evaluator socket.

    Args:
        socket_path: The path of the evaluator socket.
        timeout: The time in seconds for the full response, not for each
            read. It must be longer than the deadline of the evaluator,
            or a slow evaluation gives a timeout and not the failure.
    """

    def __init__(self, socket_path: Path, timeout: float) -> None:
        self._socket_path = socket_path
        self._timeout = timeout

    def evaluate(
        self, ref: str, machines: tuple[str, ...]
    ) -> Iterator[protocol.Response]:
        """Send one evaluate request and yield each response.

        The list of records is complete only after `evaluate-done`. A
        failure can arrive after some records. In that case, the
        evaluation failed as a whole.

        Raises:
            Error: The evaluator is not available, sent a `failure`, sent
                a message that is not valid, did not answer in time, or
                closed the connection before `evaluate-done`.
            pydantic.ValidationError: The request is not valid. The client
                does not send it.
        """
        request = protocol.EvaluateRequest(
            op=protocol.Operation.EVALUATE, ref=ref, machines=machines
        )
        deadline = time.monotonic() + self._timeout
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self._timeout)
            try:
                sock.connect(str(self._socket_path))
            except OSError as ex:
                raise Error(
                    f"could not reach the evaluator at "
                    f"{self._socket_path}: {ex}"
                ) from ex
            sock.sendall(request.to_frame())
            sock.shutdown(socket.SHUT_WR)
            yield from self._read(sock, deadline)

    def _read(
        self, sock: socket.socket, deadline: float
    ) -> Iterator[protocol.Response]:
        """Yield each message until `evaluate-done`.

        Raises:
            Error: See `evaluate`. A stream that ends without
                `evaluate-done` is an error, because the evaluator can
                stop before the last machine.
        """

        def read_once(size: int) -> bytes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            sock.settimeout(remaining)
            return sock.recv(size)

        done = False
        try:
            for frame in wire.ResponseSession(read_once).read_frames():
                try:
                    message = protocol.decode_response(frame)
                except wire.DecodeError as ex:
                    raise Error(
                        f"the evaluator sent a message this client "
                        f"cannot read: {ex}"
                    ) from ex
                if isinstance(message, protocol.Failure):
                    raise Error(message.error)
                done = isinstance(message, protocol.EvaluateDone)
                yield message
        except netstrings.errors.Error as ex:
            raise Error(f"the evaluator's answer is not readable: {ex}") from ex
        except TimeoutError as ex:
            raise Error(
                f"the evaluator did not finish within {self._timeout:g} "
                "seconds, which is longer than its own deadline; it has "
                "stopped answering"
            ) from ex
        if not done:
            raise Error(
                "the evaluator closed the connection without finishing the "
                "evaluation; see its journal for how far it reached"
            )
