"""Tests for the §2.9 orchestrator hardening helpers (safety #2, #3)."""

import os
import subprocess
import tempfile

import dobles  # type: ignore[import-untyped]
import pytest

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


# One case axis (the ControlMaster's state) fans out across the dir layout,
# the `ssh -O check` probe stub and the survival expectation.
@pytest.fixture(params=("dead-master", "live-master", "socketless"))
def sweep_case(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def ctl_dir(sweep_case: str) -> Path:
    run_dir = Path(os.environ["CLAN_DESTINY_BACKUPS_RUNDIR"])
    d = Path(tempfile.mkdtemp(prefix="clan-destiny-backups-ctl", dir=run_dir))
    if sweep_case != "socketless":
        (d / "ctl.sock").write_text("")  # a stand-in for the control socket
    return d


@pytest.fixture
def ssh_probe(sweep_case: str) -> None:
    if sweep_case == "dead-master":
        # `ssh -O check` non-zero => dead master => `-O exit` + rmtree.
        dobles.allow(subprocess).call.and_return(1)
    elif sweep_case == "live-master":
        # `ssh -O check` 0 => alive (a concurrent run) => left untouched.
        dobles.allow(subprocess).call.and_return(0)
    else:
        # A socketless dir (mid-setup or a pre-socket crash) is not a live
        # credential, so the sweep never even probes it with `ssh -O check`.
        dobles.expect(subprocess).call.never()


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
    orchestrator._sweep_stale_masters()
    assert ctl_dir.exists() is expected_survives
