# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the AR-2§2.9 hardening helpers (safety #2, #3).

The per-dataset lock stays in the orchestrator (it serialises orchestrator runs
over a shared dataset, not a property of a job); the stale-master sweep moved
onto `SshChannel.sweep_stale_masters` (it is SshChannel-specific cleanup). Both
are AR-2§2.9 orchestrator hardening, so the tests stay together here.
"""

import contextlib
import itertools
import os
import socket
import subprocess
import tempfile

import pytest

from collections.abc import Callable, Generator
from dobles import expect  # type: ignore[import-untyped]
from pathlib import Path

from clan_destiny.backups import orchestrator
from clan_destiny.backups.channel import SshChannel


# --------------------------------------------------------------------------- #
# #2 — the per-dataset flock filename is path-safe and collision-free.
# --------------------------------------------------------------------------- #


def test_lock_name_has_no_path_separators() -> None:
    name = orchestrator._lock_name("tank/foo/bar")
    assert "/" not in name
    assert name.endswith(".lock")


def test_lock_name_is_unique_per_path() -> None:
    # `tank/foo` and `tank_foo` sanitize to the same prefix; the hash suffix
    # keeps their lock files distinct so they never share a lock by accident.
    a = orchestrator._lock_name("tank/foo")
    b = orchestrator._lock_name("tank_foo")
    assert a != b
    assert orchestrator._lock_name("tank/foo") == a  # deterministic


def test_lock_name_maps_at_and_other_specials() -> None:
    name = orchestrator._lock_name("tank/foo@bar:baz")
    assert "@" not in name and ":" not in name and "/" not in name


# --------------------------------------------------------------------------- #
# #3 — the startup sweep reaps ONLY provably-dead orphan ControlMasters.
# --------------------------------------------------------------------------- #


@contextlib.contextmanager
def _chdir(path: Path) -> Generator[None, None, None]:
    old = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


# One case axis (the ControlMaster's state) fans out across the dir layout,
# the `ssh -O check` probe stub and the survival expectation.
@pytest.fixture(params=("dead-master", "live-master", "socketless"))
def sweep_case(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def ctl_dir(sweep_case: str) -> Path:
    run_dir = Path(os.environ["CLAN_DESTINY_BACKUPS_RUNDIR"])
    d = Path(tempfile.mkdtemp(prefix=SshChannel._CTL_PREFIX, dir=run_dir))
    if sweep_case != "socketless":
        # A bound AF_UNIX socket leaves a real socket file on disk (closing the
        # fd does NOT unlink it), so Path.is_socket() sees it — the faithful
        # stand-in for a lingering ControlMaster socket. Bind a SHORT relative
        # name from inside the dir to dodge the ~108-char sun_path limit on
        # long pytest paths.
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with _chdir(d):
                s.bind(SshChannel._SOCKET_NAME)
        finally:
            s.close()
    return d


@pytest.fixture
def ssh_probe(sweep_case: str, ctl_dir: Path) -> None:
    ctl_socket = ctl_dir / SshChannel._SOCKET_NAME
    check = _is_ssh_control(ctl_socket=ctl_socket, op="check")
    exit_ = _is_ssh_control(ctl_socket=ctl_socket, op="exit")
    if sweep_case == "dead-master":
        # `ssh -O check` non-zero => dead master => `-O exit` + rmtree.
        expect(subprocess).call.with_args_validator(check).and_return(1).once()
        expect(subprocess).call.with_args_validator(exit_).and_return(1).once()
    elif sweep_case == "live-master":
        # `ssh -O check` 0 => alive (a concurrent run) => left untouched.
        expect(subprocess).call.with_args_validator(check).and_return(0).once()
    else:
        # A socketless dir (mid-setup or a pre-socket crash) is not a live
        # credential, so the sweep never even probes it with `ssh -O check`.
        expect(subprocess).call.never()


def _is_ssh_control(*, ctl_socket: Path, op: str) -> Callable[..., bool]:
    def is_ssh_control(argv: list[str], **kwargs: object) -> bool:
        pairs = tuple(itertools.pairwise(argv))
        return (
            argv[:1] == ["ssh"]
            and ("-S", str(ctl_socket)) in pairs
            and ("-O", op) in pairs
        )

    return is_ssh_control


@pytest.fixture
def expected_survives(sweep_case: str) -> bool:
    # Only a provably-dead master's dir is reaped; a live master or a
    # socketless dir must be left untouched (it may be a concurrent run).
    return sweep_case != "dead-master"


def test_sweep_reaps_only_provably_dead_masters(
    ctl_dir: Path,
    ssh_probe: None,
    expected_survives: bool,
) -> None:
    SshChannel.sweep_stale_masters()
    assert ctl_dir.exists() is expected_survives
