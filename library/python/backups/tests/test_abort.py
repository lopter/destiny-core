# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the AR-2§2.9 watchdog timeout (Aborter + _wall_clock_timeout).

No bao/sshd: the Aborter is exercised with real `sleep`/`sh`/`true` processes
because the behaviour under test IS the OS process-group kill and the
single-JobTimeout semantics, which a double could not stand in for. The one
double is the SIGTERM→SIGKILL grace, dropped to 0.0 so abort() never sleeps.
"""

import os
import subprocess
import threading
import time

import pytest

from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.backups import abort, orchestrator
from clan_destiny.backups.abort import Aborter, JobTimeout


@pytest.fixture(autouse=True)
def _instant_grace() -> None:
    # dobles, not monkeypatch: the plugin restores _term_grace_s at teardown.
    # abort() must not really sleep. A test whose abort() kills a live group
    # expects the grace once; the newest expectation matches first.
    expect(abort)._term_grace_s.never()


def _assert_dead(pid: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    raise AssertionError(f"pid {pid} still alive after {timeout}s")


# --------------------------------------------------------------------------- #
# A never-fired Aborter is transparent (the default for tests / interactive).
# --------------------------------------------------------------------------- #


def test_unfired_run_returns_child_returncode() -> None:
    aborter = Aborter()
    assert aborter.run(["sh", "-c", "exit 3"]) == 3
    assert aborter.run(["true"]) == 0


def test_spawn_is_a_process_group_leader() -> None:
    # start_new_session makes the child lead its own group (pgid == pid), which
    # is what lets abort() killpg the whole transfer tree.
    aborter = Aborter()
    proc = aborter.spawn(["sleep", "30"])
    try:
        assert os.getpgid(proc.pid) == proc.pid
    finally:
        proc.kill()
        proc.wait()


# --------------------------------------------------------------------------- #
# abort() kills the WHOLE group, not just the direct child (the rsync→ssh gap).
# --------------------------------------------------------------------------- #


def test_abort_kills_the_whole_group() -> None:
    aborter = Aborter()
    # A shell that forks a child `sleep` and waits: both share the new session's
    # group. The stdlib's direct-child kill would orphan the grandchild; killpg
    # must reap both.
    proc = aborter.spawn(
        ["sh", "-c", "sleep 30 & echo $!; wait"],
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    child_pid = int(proc.stdout.readline())
    assert os.getpgid(child_pid) == proc.pid  # the grandchild shares the group

    expect(abort)._term_grace_s.and_return(0.0).once()
    aborter.abort("boom")

    assert proc.wait(timeout=5) < 0  # parent killed by a signal
    _assert_dead(child_pid)  # and so is the grandchild


# --------------------------------------------------------------------------- #
# Single-JobTimeout semantics: a killed child surfaces as JobTimeout, not as an
# ordinary non-zero return (which would double-email, AR-2§2.9).
# --------------------------------------------------------------------------- #


def test_run_raises_jobtimeout_when_aborted_mid_wait() -> None:
    aborter = Aborter()
    captured: dict[str, BaseException] = {}

    def worker() -> None:
        try:
            aborter.run(["sleep", "30"])
        except BaseException as ex:  # noqa: BLE001 - capturing for the assert
            captured["exc"] = ex

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.2)  # let the sleep register before we fire
    expect(abort)._term_grace_s.and_return(0.0).once()
    aborter.abort("timed out")
    t.join(timeout=5)

    assert not t.is_alive()
    assert isinstance(captured.get("exc"), JobTimeout)


def test_spawn_after_fired_refuses_to_start_new_work() -> None:
    aborter = Aborter()
    aborter.abort("already over")
    with pytest.raises(JobTimeout):
        aborter.spawn(["true"])


def test_wait_rejects_a_proc_it_did_not_spawn() -> None:
    # The spawn↔wait coupling: waiting a foreign proc (its group is untracked,
    # so a timeout could not kill it) trips the assertion.
    aborter = Aborter()
    proc = subprocess.Popen(["true"])
    try:
        with pytest.raises(AssertionError):
            aborter.wait(proc)
    finally:
        proc.wait()


# --------------------------------------------------------------------------- #
# The context manager: it fires, aborts the registered work, and re-raises.
# --------------------------------------------------------------------------- #


def test_wall_clock_timeout_fires_aborts_and_raises() -> None:
    aborter = Aborter()
    expect(abort)._term_grace_s.and_return(0.0).once()
    with pytest.raises(JobTimeout):
        with orchestrator._wall_clock_timeout(1, "slow", aborter):
            aborter.run(["sleep", "30"])  # killed at ~1s; run() re-raises
    # abort() runs on the watchdog thread, which nothing joins: wait for it,
    # so that it reads the grace before dobles verifies.
    for thread in threading.enumerate():
        if isinstance(thread, threading.Timer):
            thread.join(timeout=5)


def test_wall_clock_timeout_is_a_noop_when_the_body_is_fast() -> None:
    aborter = Aborter()
    with orchestrator._wall_clock_timeout(3600, "fast", aborter):
        assert aborter.run(["true"]) == 0
    assert not aborter.fired
