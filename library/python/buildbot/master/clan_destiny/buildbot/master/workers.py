# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The workers of the master, their PB listener, and Wake-on-LAN.

The build host suspends itself when it is idle. Its worker is latent: a
magic packet wakes the host, and the worker connects. The other worker
runs in the master process, for the commands on the host of the master.

`LatentWorkerFailedToSubstantiate` and other generic exceptions cause a
RETRY. buildbot then queues the build request again, with no limit.
Only `LatentWorkerCannotSubstantiate` stops the build as EXCEPTION.
Thus, `start_instance` applies the deadline, and `check_instance`
always succeeds.
"""

import socket
from collections.abc import Generator
from typing import Any

import buildbot.process.build
import buildbot.process.workerforbuilder
import buildbot.worker.protocols.base
from buildbot import interfaces
from buildbot.util import misc
from buildbot.worker import base, latent, local
from twisted.internet import defer, task
from twisted.python import log

from clan_destiny.buildbot.master import settings
from clan_destiny.buildbot.master.constants.workers import (
    WOL_ADDRESS_REPEATS,
    WOL_BUILD_WAIT_TIMEOUT_SEC,
    WOL_LIMITED_BROADCAST,
    WOL_LIVENESS_TIMEOUT_SEC,
    WOL_POLL_INTERVAL_SEC,
    WOL_PORT,
    WOL_RESEND_INTERVAL_SEC,
    WOL_START_TIMEOUT_SEC,
    WOL_SYNC_BYTES,
)


def build_worker() -> str:
    """Return the name of the build host worker, which is its host name."""
    return settings.current().workers.latent.host


def local_worker() -> str:
    """Return the name of the worker in the master process."""
    return settings.current().workers.local.host


def initialize() -> list[base.AbstractWorker]:
    """Return the latent worker of the build host and the local worker."""
    latent = settings.current().workers.latent
    return [
        WolLatentWorker(
            name=latent.host,
            password=settings.read_secret(latent.password_path),
            mac=latent.wake_on_lan.mac,
            interface=latent.wake_on_lan.interface,
            start_timeout=WOL_START_TIMEOUT_SEC,
        ),
        local.LocalWorker(local_worker()),
    ]


def protocols() -> dict[str, dict[str, str]]:
    """Return the value of `c['protocols']`, with the PB listener.

    The PB listener cannot use a unix socket. The dispatcher reads the
    port of the listening address, and a `UNIXAddress` has no port, so
    the master raises `AttributeError` at start.
    """
    return {"pb": {"port": settings.current().workers.pb.descriptor}}


class WolLatentWorker(latent.AbstractLatentWorker):
    """A latent worker on a host that Wake-on-LAN wakes.

    The worker can connect at any time, not only after a magic packet, so
    `build_wait_timeout` is always `WOL_BUILD_WAIT_TIMEOUT_SEC`.

    Args:
        name: The name of the worker.
        password: The PB password of the worker.
        mac: The MAC address of the host.
        interface: The network interface that sends the magic packet.
        start_timeout: The time in seconds for the worker to connect.
        **kwargs: The other arguments of `AbstractLatentWorker`.

    Raises:
        ValueError: `mac` or `interface` is not valid.
    """

    def __init__(
        self,
        name: str,
        password: str,
        mac: str,
        interface: str,
        start_timeout: float = WOL_START_TIMEOUT_SEC,
        **kwargs: Any,
    ) -> None:
        self.mac = mac
        self.interface = interface_name(interface)
        self.start_timeout = start_timeout
        self._packet = magic_packet(mac)
        kwargs["build_wait_timeout"] = WOL_BUILD_WAIT_TIMEOUT_SEC
        super().__init__(name, password, **kwargs)

    def substantiate(
        self,
        wfb: buildbot.process.workerforbuilder.LatentWorkerForBuilder,
        build: buildbot.process.build.Build,
    ) -> defer.Deferred[bool]:
        """Substantiate the worker, and check an idle connection first.

        buildbot uses a connected worker again without a wake, also a
        worker that connected when no build asked for it. If the host
        suspended and kept the connection, the buildbot ping before the
        build waits with no deadline. Thus, an idle worker must answer
        in `WOL_LIVENESS_TIMEOUT_SEC`, or the master drops the connection
        and wakes the host. A worker with builds is not checked, because a
        disconnection stops its builds.
        """
        if (
            self.state
            in (latent.States.SUBSTANTIATED, latent.States.NOT_SUBSTANTIATED)
            and self.conn is not None
            and not self.building - {wfb}
        ):
            return self._substantiate_if_answering(wfb, build)
        answer: defer.Deferred[bool] = super().substantiate(wfb, build)
        return answer

    @defer.inlineCallbacks
    def _substantiate_if_answering(
        self,
        wfb: buildbot.process.workerforbuilder.LatentWorkerForBuilder,
        build: buildbot.process.build.Build,
    ) -> Generator[defer.Deferred[Any], Any, bool]:
        conn = self.conn
        assert conn is not None
        alive = yield answers(
            conn, self.master.reactor, WOL_LIVENESS_TIMEOUT_SEC
        )
        if not alive and self.conn is conn:
            log.msg(
                f"{self.name} did not answer within "
                f"{WOL_LIVENESS_TIMEOUT_SEC} seconds although it is "
                "attached; dropping the connection and waking the host"
            )
            yield self._disconnect(conn)
        substantiated: bool = yield super().substantiate(wfb, build)
        return substantiated

    @defer.inlineCallbacks
    def start_instance(
        self, build: buildbot.process.build.Build
    ) -> Generator[defer.Deferred[Any], Any, bool]:
        """Wake the host, then wait for the worker to connect.

        The magic packet goes again each `WOL_RESEND_INTERVAL_SEC` until
        the worker connects.

        Raises:
            LatentWorkerCannotSubstantiate: The worker did not connect in
                `start_timeout` seconds.
        """
        self.wake()
        now = self.master.reactor.seconds()
        deadline = now + self.start_timeout
        next_wake = now + WOL_RESEND_INTERVAL_SEC
        while self.conn is None:
            now = self.master.reactor.seconds()
            if now >= next_wake:
                self.wake()
                next_wake = now + WOL_RESEND_INTERVAL_SEC
            remaining = deadline - now
            if remaining <= 0:
                raise interfaces.LatentWorkerCannotSubstantiate(
                    self.name,
                    f"{self.mac} did not connect within "
                    f"{self.start_timeout:.0f} seconds of the first magic "
                    f"packet sent on {self.interface}. The host is "
                    "powered off, its Wake-on-LAN link setting is not "
                    "applied, or its worker unit failed to start",
                )
            yield task.deferLater(
                self.master.reactor,
                min(WOL_POLL_INTERVAL_SEC, remaining),
            )
        return True

    def wake(self) -> None:
        """Broadcast the magic packet on the network interface.

        The socket is bound to the interface. Without this, the limited
        broadcast follows the default route, which can be `tailscale0`.
        """
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_BINDTODEVICE,
                self.interface.encode(),
            )
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(self._packet, (WOL_LIMITED_BROADCAST, WOL_PORT))

    def stop_instance(self, fast: bool = False) -> defer.Deferred[bool]:
        """Do nothing. The host suspends itself."""
        return defer.succeed(True)

    def check_instance(self) -> tuple[bool, str]:
        """Always report the instance as good.

        buildbot changes a false answer into
        `LatentWorkerFailedToSubstantiate`, which causes a RETRY.
        """
        return (True, "")


def answers(
    conn: buildbot.worker.protocols.base.Connection,
    reactor: Any,
    timeout_sec: int,
) -> defer.Deferred[bool]:
    """Return True if the worker answers a `print` in `timeout_sec`.

    A connection to a host that is not there does not fail until the
    kernel stops its retransmissions. Thus, the request has a deadline.
    """
    asked: defer.Deferred[Any] = conn.remotePrint(message="liveness check")
    misc.cancelAfter(timeout_sec, asked, reactor)
    answered: defer.Deferred[bool] = asked.addCallbacks(
        lambda _: True, lambda _: False
    )
    return answered


def interface_name(interface: str) -> str:
    """Return `interface`, if it is not empty.

    With an empty name, `SO_BINDTODEVICE` removes the binding. That needs
    `CAP_NET_RAW`, so the error would be about a permission. This does
    not check that the interface exists, because it can appear later.

    Raises:
        ValueError: `interface` is empty.
    """
    if not interface.strip():
        raise ValueError(
            "the Wake-on-LAN interface name is empty; it names the "
            "master's own interface on the build host's segment, and the "
            "magic packet has to be bound to one"
        )
    return interface


def magic_packet(mac: str) -> bytes:
    """Return the magic packet for `mac`.

    Raises:
        ValueError: `mac` is not a MAC address of six bytes.
    """
    digits = mac.replace(":", "").replace("-", "").replace(".", "")
    try:
        address = bytes.fromhex(digits)
    except ValueError as ex:
        raise ValueError(f"{mac!r} is not a hardware address: {ex}") from ex
    if len(address) != 6:
        raise ValueError(
            f"{mac!r} has {len(address)} octets; a Wake-on-LAN target "
            "address has six"
        )
    return b"\xff" * WOL_SYNC_BYTES + address * WOL_ADDRESS_REPEATS
