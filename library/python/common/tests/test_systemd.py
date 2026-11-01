# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the selection of a systemd socket by its name.

The descriptors are real sockets, thus each test can compare the
descriptor numbers.
"""

import socket
import socketserver
from dataclasses import dataclass

import dobles  # type: ignore[import-untyped]
import pytest
import systemd.daemon

from clan_destiny.common import systemd as common_systemd

WANTED = "clan-destiny-signer"


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:  # pragma: no cover - never served here
        pass


@dataclass(frozen=True)
class Case:
    #: The names that systemd reports, in sequence.
    names: tuple[str, ...]
    #: The index in `names` of the socket that the server must use, or
    #: None if the server must refuse.
    adopts: int | None
    #: The names that the error message must contain.
    reported: tuple[str, ...]


_CASES: dict[str, Case] = {
    "only-socket": Case(names=(WANTED,), adopts=0, reported=()),
    "second-of-two": Case(
        names=("some-other-socket", WANTED), adopts=1, reported=()
    ),
    "first-of-two": Case(
        names=(WANTED, "some-other-socket"), adopts=0, reported=()
    ),
    "name-not-passed": Case(
        names=("some-other-socket",),
        adopts=None,
        reported=("some-other-socket",),
    ),
    "no-socket-at-all": Case(names=(), adopts=None, reported=("nothing",)),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    result: Case = request.param
    return result


@pytest.fixture
def descriptors(
    case: Case,
) -> list[socket.socket]:
    """Return one real socket for each name.

    The sockets stay open during the test, because the server uses the
    descriptor number.
    """
    sockets = [socket.socketpair()[0] for _ in range(len(case.names))]
    return sockets


@pytest.fixture
def listen_fds(case: Case, descriptors: list[socket.socket]) -> dict[int, str]:
    reported = {
        handle.fileno(): name
        for handle, name in zip(descriptors, case.names, strict=True)
    }
    dobles.allow(systemd.daemon).listen_fds_with_names.and_return(reported)
    return reported


def test_adopts_the_named_descriptor(
    case: Case, descriptors: list[socket.socket], listen_fds: dict[int, str]
) -> None:
    if case.adopts is None:
        with pytest.raises(ValueError) as caught:
            common_systemd.UnixStreamServer(WANTED, _Handler)
        for name in case.reported:
            assert name in str(caught.value)
        return

    adopted = descriptors[case.adopts]
    expected = adopted.fileno()
    server = common_systemd.UnixStreamServer(WANTED, _Handler)
    try:
        assert server.fileno() == expected
    finally:
        # The server does not duplicate the descriptor. Detach the
        # fixture socket, or the descriptor closes two times, and the
        # second close can close the socket of a different test.
        adopted.detach()
        server.server_close()


def test_the_threading_server_detaches_its_threads(
    descriptors: list[socket.socket], listen_fds: dict[int, str]
) -> None:
    """`ThreadingMixIn` is first in the bases, and threads are daemons."""
    assert common_systemd.ThreadingUnixStreamServer.daemon_threads is True
    order = common_systemd.ThreadingUnixStreamServer.__mro__
    assert order.index(socketserver.ThreadingMixIn) < order.index(
        common_systemd.UnixStreamServer
    )


@pytest.mark.parametrize(
    "names",
    [(WANTED,)],
    ids=["only-socket"],
)
def test_the_threading_server_adopts_the_same_descriptor(
    names: tuple[str, ...],
) -> None:
    """The threading server selects the same socket."""
    handle = socket.socketpair()[0]
    expected = handle.fileno()
    dobles.allow(systemd.daemon).listen_fds_with_names.and_return(
        {expected: names[0]}
    )
    server = common_systemd.ThreadingUnixStreamServer(WANTED, _Handler)
    try:
        assert server.fileno() == expected
    finally:
        handle.detach()
        server.server_close()
