# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Aborter: a thread-safe, watchdog-driven kill handle for one job's subprocess
tree (spec AR-2§2.9).

The per-job wall-clock timeout (`orchestrator._wall_clock_timeout`) runs as a
`threading.Timer`, NOT a SIGALRM handler. That buys three things over the old
signal: it works off the main thread, it nests (one Timer per job, no single
global alarm), and it never injects an exception at an arbitrary bytecode
boundary — so a timeout can no longer land inside a context manager's teardown.

On expiry the timer calls `Aborter.abort()`, which SIGKILLs every registered
process group. The main thread — blocked in one of the Aborter's `wait()` /
`communicate()` / `run()` calls on a now-dead child — returns, waits for the
abort to send its last signal, and re-raises `JobTimeout`: the job unwinds only
when the abort is complete. So the timeout still surfaces as a single exception
caught by the per-job isolation in `orchestrator.run()` (one FAILED email),
exactly as the SIGALRM version did, instead of the killed child being mistaken
for an ordinary transfer failure (which would double-email).

Transfer subprocesses are spawned with `start_new_session=True` so each leads
its own process group; `killpg` then collapses a whole `rsync`→`ssh` or
`zfs send`→`ssh` tree, not just the immediate child (the stdlib's own
`Popen.kill()` reaches only the direct child, so rsync's `ssh` would be
orphaned). The ControlMaster is deliberately NOT managed here: it is a separate
`-f` daemon torn down by `ssh -O exit` on the normal unwind once the blocking
wait is released (channel.py), and group-killing it would defeat the reuse it
exists for.
"""

import logging
import os
import signal
import subprocess
import threading
import time

from collections.abc import Mapping, Sequence

from clan_destiny.backups import utils

logger = logging.getLogger("backups.abort")

# Grace between SIGTERM and the SIGKILL hammer: lets ssh close its channel so
# the server reaps its forced command promptly, before the hard kill.
_TERM_GRACE_S = 3.0


def _term_grace_s() -> float:
    # A seam (mirrors orchestrator._job_timeout_s) so tests can double this to
    # 0.0 — abort() must not really sleep under test.
    return _TERM_GRACE_S


class JobTimeout(Exception):
    """Raised in the main thread when a job exceeds its wall-clock timeout
    (AR-2§2.9); caught by the per-job try/except in `orchestrator.run()`."""


class Aborter:
    """Tracks the process groups of one job's transfer subprocesses so a
    watchdog can kill them all at once. A fresh Aborter that is never
    `abort()`ed behaves like plain `subprocess` (the default for tests and the
    interactive path); the orchestrator hands the live job the same Aborter its
    timeout fires."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fired = False
        self._message = "job exceeded its wall-clock timeout"
        self._groups: set[int] = set()
        self._complete = threading.Event()

    # ---- watchdog side --------------------------------------------------

    def abort(self, message: str) -> None:
        """Fire once (idempotent): SIGTERM every live group, then SIGKILL any
        that survive the grace. Runs in the timer thread, so it must never raise
        into that thread.

        SIGTERM lets ssh close its channel cleanly (so the server reaps its
        forced command promptly); the SIGKILL is the backstop for anything that
        ignores it. The backends are resumable/idempotent (zfs `receive -s`,
        rsync `--partial`), so the hard kill is safe. The group leader is reaped
        by the main thread's Aborter.wait/communicate (no zombie leak).

        The SIGKILL pass re-reads the live set under the lock rather than
        reusing the SIGTERM snapshot: a group the main thread has already reaped
        and de-registered during the grace is skipped, so a possibly-reused pgid
        is not signalled."""
        with self._lock:
            if self._fired:
                return
            self._fired = True
            self._message = message
            groups = list(self._groups)
        # Signal outside the lock. A spawn racing us either took the lock first
        # — its group is in `groups` — or sees `_fired` and refuses to start
        # (see spawn()), so nothing escapes the sweep.
        try:
            for pgid in groups:
                _signal_group(pgid, signal.SIGTERM)
            if not groups:
                return
            time.sleep(_term_grace_s())
            with self._lock:
                survivors = list(self._groups)
            for pgid in survivors:
                _signal_group(pgid, signal.SIGKILL)
        finally:
            self._complete.set()

    @property
    def fired(self) -> bool:
        with self._lock:
            return self._fired

    # ---- job side -------------------------------------------------------

    def spawn(
        self,
        argv: Sequence[str],
        *,
        stdin: utils.Redirect = None,
        stdout: utils.Redirect = None,
        stderr: utils.Redirect = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.Popen[bytes]:
        """Popen `argv` as a process-group leader and register it. Refuses (with
        `JobTimeout`) if we already aborted, so no new work starts after expiry.
        Spawning under the lock makes the register/abort handoff race-free."""
        with self._lock:
            fired, message = self._fired, self._message
            if not fired:
                proc = subprocess.Popen(
                    argv,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    env=env,
                    start_new_session=True,
                )
                # start_new_session makes the child a session+group leader, so
                # its process-group id equals its pid.
                self._groups.add(proc.pid)
                return proc
        # Outside the lock: abort() takes it after the grace.
        self._complete.wait()
        raise JobTimeout(message)

    def wait(self, proc: subprocess.Popen[bytes]) -> int:
        """Wait for a spawned proc, deregister it, and re-raise `JobTimeout` if
        we aborted while it ran (so a killed child is reported as the timeout,
        not an ordinary failure)."""
        self._require_spawned(proc)
        try:
            return proc.wait()
        finally:
            self._reap(proc)

    def communicate(
        self,
        proc: subprocess.Popen[bytes],
        input: bytes | None = None,
    ) -> tuple[bytes, bytes]:
        self._require_spawned(proc)
        try:
            return proc.communicate(input)
        finally:
            self._reap(proc)

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: utils.Redirect = None,
        stdout: utils.Redirect = None,
        stderr: utils.Redirect = None,
        env: Mapping[str, str] | None = None,
    ) -> int:
        return self.wait(
            self.spawn(
                argv, stdin=stdin, stdout=stdout, stderr=stderr, env=env
            )
        )

    def _require_spawned(self, proc: subprocess.Popen[bytes]) -> None:
        # wait()/communicate() only make sense for a proc THIS Aborter spawned
        # and has not yet reaped: otherwise its group is untracked and a timeout
        # could not kill it. Asserts the spawn↔wait coupling is not bypassed.
        with self._lock:
            assert proc.pid in self._groups, (
                f"Aborter.wait/communicate on pid {proc.pid} it did not spawn"
            )

    def _reap(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._groups.discard(proc.pid)
            fired, message = self._fired, self._message
        if fired:
            # wait() and communicate() call this from a `finally`. Thus this
            # raise replaces the exit status of the killed child, or the error
            # of the wait, with JobTimeout. Wait for abort() to end first. An
            # unwind of the job during the grace runs `ssh -O exit`, which cuts
            # the channel that the grace lets ssh close.
            self._complete.wait()
            raise JobTimeout(message)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass  # already gone
    except OSError as ex:
        logger.warning("could not signal process group %d: %s", pgid, ex)
