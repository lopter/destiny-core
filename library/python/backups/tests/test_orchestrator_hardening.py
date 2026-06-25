"""Tests for the §2.9 orchestrator hardening helpers (safety #2, #3)."""

import os
import subprocess

import dobles  # type: ignore[import-untyped]

from pathlib import Path

from clan_destiny.backups import orchestrator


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


def _ctl_dir(with_socket: bool) -> Path:
    run_dir = Path(os.environ["CLAN_DESTINY_BACKUPS_RUNDIR"])
    import tempfile

    d = Path(tempfile.mkdtemp(prefix="clan-destiny-backups-ctl", dir=run_dir))
    if with_socket:
        (d / "ctl.sock").write_text("")  # a stand-in for the control socket
    return d


def test_sweep_reaps_a_dead_master(monkeypatch: object) -> None:
    d = _ctl_dir(with_socket=True)
    # `ssh -O check` non-zero => dead master => `-O exit` + rmtree.
    dobles.allow(subprocess).call.and_return(1)
    orchestrator._sweep_stale_masters()
    assert not d.exists()


def test_sweep_keeps_a_live_master() -> None:
    d = _ctl_dir(with_socket=True)
    # `ssh -O check` 0 => alive (a concurrent run) => left untouched.
    dobles.allow(subprocess).call.and_return(0)
    orchestrator._sweep_stale_masters()
    assert d.exists()


def test_sweep_leaves_socketless_dir_untouched() -> None:
    # A dir without a socket (mid-setup or a pre-socket crash) is not a live
    # credential and must not be wiped (it may be a concurrent run setting up).
    d = _ctl_dir(with_socket=False)
    dobles.expect(subprocess).call.never()  # no ssh probe at all
    orchestrator._sweep_stale_masters()
    assert d.exists()
