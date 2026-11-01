# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `peers`. The tests read the credentials from a real socket pair."""

import os
import pwd
import socket
from collections.abc import Iterator

import pytest

from clan_destiny.buildbot.common import peers


@pytest.fixture
def pair() -> Iterator[socket.socket]:
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with ours, theirs:
        yield ours


def test_an_accepted_peer_is_returned(pair: socket.socket) -> None:
    peer = peers.check(pair, frozenset({os.getuid()}))
    assert peer.uid == os.getuid()
    assert peer.pid == os.getpid()


def test_a_peer_outside_the_set_is_refused(pair: socket.socket) -> None:
    """The error message gives the uid of the peer."""
    with pytest.raises(peers.PeerError, match=str(os.getuid())):
        peers.check(pair, frozenset({os.getuid() + 1}))


def test_an_unknown_account_is_refused_at_resolution() -> None:
    name = "clan-destiny-no-such-account"
    with pytest.raises(peers.PeerError, match=name):
        peers.uids_of([name])


def test_a_known_account_resolves() -> None:
    assert peers.uids_of([pwd.getpwuid(os.getuid()).pw_name]) == frozenset(
        {os.getuid()}
    )
