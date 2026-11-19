# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the Wake-on-LAN latent worker.

The master host has more than one interface, so a broadcast can go out
on the tailnet. The tests use a fake socket and check the socket options
in sequence, because a wake on the wrong interface looks like a host
that did not wake.
"""

import socket
import types
import unittest.mock
from typing import Any, NamedTuple, Self, cast

import pytest
from buildbot import interfaces
from buildbot.worker import latent
from dobles import expect  # type: ignore[import-untyped]
from twisted.internet import defer, task
from twisted.python import failure

from clan_destiny.buildbot.master import workers
from clan_destiny.buildbot.master.constants.workers import (
    WOL_ADDRESS_REPEATS,
    WOL_LIMITED_BROADCAST,
    WOL_POLL_INTERVAL_SEC,
    WOL_PORT,
    WOL_RESEND_INTERVAL_SEC,
    WOL_SYNC_BYTES,
)

MAC = "00:11:22:33:44:55"
INTERFACE = "eth0"


class _FakeSocket:
    """Records what `wake` asks of a socket, in the order it asks."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append(("close",))

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.calls.append(("setsockopt", level, option, value))

    def sendto(self, payload: bytes, destination: Any) -> int:
        self.calls.append(("sendto", payload, destination))
        return len(payload)


def _worker(interface: str = INTERFACE) -> workers.WolLatentWorker:
    return workers.WolLatentWorker(
        name="wks-aaa-builder", password="x", mac=MAC, interface=interface
    )


def test_the_socket_is_bound_to_the_interface_before_it_broadcasts() -> None:
    """The bind must come before the send, or it has no effect on it."""
    fake = _FakeSocket()
    expect(socket).socket.with_args(
        socket.AF_INET, socket.SOCK_DGRAM
    ).and_return(fake).once()

    _worker().wake()

    options = [c for c in fake.calls if c[0] == "setsockopt"]
    sends = [c for c in fake.calls if c[0] == "sendto"]
    assert options[0] == (
        "setsockopt",
        socket.SOL_SOCKET,
        socket.SO_BINDTODEVICE,
        INTERFACE.encode(),
    )
    assert (
        "setsockopt",
        socket.SOL_SOCKET,
        socket.SO_BROADCAST,
        1,
    ) in options
    assert fake.calls.index(sends[0]) > fake.calls.index(options[0])


def test_the_packet_goes_to_the_limited_broadcast_address() -> None:
    """The bind selects the link, so a subnet broadcast is not necessary."""
    fake = _FakeSocket()
    expect(socket).socket.with_args(
        socket.AF_INET, socket.SOCK_DGRAM
    ).and_return(fake).once()

    _worker().wake()

    sent = next(c for c in fake.calls if c[0] == "sendto")
    assert sent[2] == (WOL_LIMITED_BROADCAST, WOL_PORT)
    assert sent[1] == workers.magic_packet(MAC)


def test_an_empty_interface_is_refused_when_the_worker_is_built() -> None:
    """The kernel reads an empty name as "unbind", which needs a capability.

    Without this check, the error names the capability, not the empty value.
    """
    with pytest.raises(ValueError, match="interface name is empty"):
        _worker(interface="   ")


@pytest.mark.parametrize(
    "mac", ["00:11:22:33:44", "00-11-22-33-44-55-66", "zz:11:22:33:44:55"]
)
def test_a_hardware_address_that_cannot_work_is_refused(mac: str) -> None:
    """A packet with a bad address sends without error and wakes nothing."""
    with pytest.raises(ValueError):
        workers.magic_packet(mac)


def test_the_packet_is_the_sync_bytes_then_the_address_repeated() -> None:
    packet = workers.magic_packet(MAC)
    address = bytes.fromhex("001122334455")
    assert packet == b"\xff" * WOL_SYNC_BYTES + address * WOL_ADDRESS_REPEATS


def test_the_wake_is_repeated_until_the_worker_attaches() -> None:
    """The worker sends a packet each interval, because a packet can be lost.

    A packet can also arrive while the host goes into suspend, and then
    the interface does not listen yet.
    """
    clock = task.Clock()
    worker = _worker()
    expect(worker).master.and_return(types.SimpleNamespace(reactor=clock))
    # One packet at the start, then one after each full interval.
    packets = 3
    expect(worker).wake.exactly(packets)

    outcome: list[Any] = []
    worker.start_instance(build=cast(Any, None)).addBoth(outcome.append)
    for _ in range(int(2.5 * WOL_RESEND_INTERVAL_SEC / WOL_POLL_INTERVAL_SEC)):
        clock.advance(WOL_POLL_INTERVAL_SEC)
    assert not outcome

    worker.conn = cast(Any, object())
    clock.advance(WOL_POLL_INTERVAL_SEC)
    assert outcome == [True]


def test_a_host_that_never_attaches_is_a_terminal_failure() -> None:
    """Buildbot does not retry `LatentWorkerCannotSubstantiate`."""
    clock = task.Clock()
    worker = _worker()
    expect(worker).master.and_return(types.SimpleNamespace(reactor=clock))
    expect(worker).wake.and_return(None)

    outcome: list[Any] = []
    worker.start_instance(build=cast(Any, None)).addBoth(outcome.append)
    clock.advance(WOL_POLL_INTERVAL_SEC)
    while not outcome:
        clock.advance(WOL_POLL_INTERVAL_SEC)
    (reason,) = outcome
    assert isinstance(reason, failure.Failure)
    assert reason.check(interfaces.LatentWorkerCannotSubstantiate)


def test_a_worker_that_connects_when_no_build_asks_is_accepted() -> None:
    """The build host is awake most of the time, so its worker connects at
    each boot and resume, before a build asks for it.

    A refusal disconnects the worker, and the worker then exits.
    """
    worker = _worker()
    # `reconfigService` reads the arguments of the constructor.
    worker.build_wait_timeout = worker._config_kwargs["build_wait_timeout"]
    expect(worker)._disconnect.never()
    # `object()` is not a connection: `attached` of buildbot fails on it,
    # and then insubstantiates the worker.
    expect(worker).insubstantiate.and_return(defer.succeed(None)).once()

    outcome: list[object] = []
    worker.attached(cast(Any, object())).addBoth(outcome.append)
    assert outcome == [None]


class _FakeConnection:
    def __init__(self, reply: defer.Deferred[None]) -> None:
        self._reply = reply

    def remotePrint(self, message: str) -> defer.Deferred[None]:
        return self._reply


def test_an_attached_worker_that_answers_is_reused() -> None:
    clock = task.Clock()
    outcome: list[bool] = []
    workers.answers(
        cast(Any, _FakeConnection(defer.succeed(None))), clock, 10
    ).addCallback(outcome.append)
    assert outcome == [True]


def test_an_attached_worker_that_does_not_answer_is_given_up_on() -> None:
    """A host that suspended with a live connection never answers.

    The connection does not fail until the kernel stops its
    retransmissions. The timeout makes the master wake the host in seconds.
    """
    clock = task.Clock()
    outcome: list[bool] = []
    workers.answers(
        cast(Any, _FakeConnection(defer.Deferred())), clock, 10
    ).addCallback(outcome.append)
    clock.advance(9)
    assert not outcome
    clock.advance(1)
    assert outcome == [False]


class _LivenessCase(NamedTuple):
    state: latent.States
    others: bool
    asked: bool


_LIVENESS_CASES: dict[str, _LivenessCase] = {
    "idle-worker-is-asked": _LivenessCase(
        state=latent.States.SUBSTANTIATED, others=False, asked=True
    ),
    "busy-worker-is-not-asked": _LivenessCase(
        state=latent.States.SUBSTANTIATED, others=True, asked=False
    ),
    "worker-that-connected-unasked-is-asked": _LivenessCase(
        state=latent.States.NOT_SUBSTANTIATED, others=False, asked=True
    ),
}


@pytest.mark.parametrize(
    ("state", "others", "asked"),
    tuple(_LIVENESS_CASES.values()),
    ids=tuple(_LIVENESS_CASES),
)
def test_only_an_idle_attached_worker_is_asked_to_answer(
    monkeypatch: pytest.MonkeyPatch,
    state: latent.States,
    others: bool,
    asked: bool,
) -> None:
    """Only an idle worker gets a ping, because a busy worker can be slow.

    A drop of its connection kills the running build. The build that
    asks now counts as busy, so only other builds count. A worker that
    connected when no build asked for it is reused without a wake too.
    """
    worker = _worker()
    this = object()
    running = {this, object()} if others else {this}
    worker.state = state
    worker.conn = cast(Any, object())
    expect(worker).building.and_return(running)
    # dobles cannot double a method on a class, and `substantiate` calls
    # this one through `super()`.
    parent = unittest.mock.create_autospec(
        latent.AbstractLatentWorker.substantiate,
        return_value=defer.succeed(True),
    )
    monkeypatch.setattr(latent.AbstractLatentWorker, "substantiate", parent)
    check = expect(worker)._substantiate_if_answering
    if asked:
        check.and_return(defer.succeed(True)).once()
    else:
        check.never()

    outcome: list[bool] = []
    worker.substantiate(cast(Any, this), cast(Any, None)).addCallback(
        outcome.append
    )
    assert outcome == [True]
    if asked:
        parent.assert_not_called()
    else:
        parent.assert_called_once_with(worker, this, None)
