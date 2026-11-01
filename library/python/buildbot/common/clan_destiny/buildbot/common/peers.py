# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Find the account on the other end of a unix socket, and check it.

The kernel records `SO_PEERCRED` at `connect` time, thus the peer cannot
forge it. The check accepts a list of accounts and not a group, because
a group can get a new member for an unrelated reason.
"""

import pwd
import socket
import struct
from collections.abc import Iterable
from typing import NamedTuple


class PeerError(Exception):
    """The peer is not an account that the service accepts."""


def uids_of(names: Iterable[str]) -> frozenset[int]:
    """Return the uids of the accounts in `names`.

    Call this when the service starts, thus an unknown name stops the start.

    Raises:
        PeerError: An account does not exist on this host.
    """
    uids = set()
    for name in sorted(names):
        try:
            uids.add(pwd.getpwnam(name).pw_uid)
        except KeyError as ex:
            raise PeerError(
                f"{name} is named as a peer of this service and is not an "
                "account on this host; the service would refuse every "
                "request from it"
            ) from ex
    return frozenset(uids)


def check(sock: socket.socket, accepted: frozenset[int]) -> "Credentials":
    """Return the credentials of the peer of `sock`.

    Raises:
        PeerError: The uid of the peer is not in `accepted`.
    """
    peer = credentials(sock)
    if peer.uid not in accepted:
        raise PeerError(
            f"uid {peer.uid} (pid {peer.pid}) is not an account this "
            f"service accepts; it accepts "
            f"{', '.join(str(uid) for uid in sorted(accepted))}"
        )
    return peer


def credentials(sock: socket.socket) -> "Credentials":
    """Return the pid, uid and gid of the peer, as the kernel recorded them."""
    layout = "3i"
    raw = sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(layout)
    )
    pid, uid, gid = struct.unpack(layout, raw)
    return Credentials(pid=pid, uid=uid, gid=gid)


class Credentials(NamedTuple):
    pid: int
    uid: int
    gid: int
