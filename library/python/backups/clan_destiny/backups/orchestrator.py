# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The fleet-level dump/restore loop (spec AR-2§2.6, AR-2§2.8, AR-2§2.9).

A single function driven by `BackupAction` and an optional `--job` filter. The
per-type behaviour lives in the `BackupJob` subclasses; this selects jobs,
checks readiness (dispatched on job type, AR-2§2.8), and runs each job under three
hardening properties (AR-2§2.9): a per-dataset non-blocking lock (contention is
"skip", not "fail"), per-job `try/except` isolation (one failure does not abort
the rest), and a per-job wall-clock timeout (a stuck job fails and the loop
proceeds).
"""

import asyncio
import contextlib
import errno
import fcntl
import hashlib
import logging
import os
import random
import re
import threading

from collections.abc import Generator, Sequence
from pathlib import Path

from clan_destiny.backups import channel, config, email, utils
from clan_destiny.backups.abort import Aborter, JobTimeout
from clan_destiny.backups.job import BackupJob, ZfsBackupJob
from clan_destiny.backups.result import BackupResult

logger = logging.getLogger("backups.orchestrator")

# A finite per-job wall-clock backstop (AR-2§2.9), above the SSH-level liveness
# guards (ConnectTimeout/ServerAlive*, AR-2§1.4) and below the systemd
# TimeoutStartSec (AR-2§5.4). This is only the FALLBACK for a hand-run with no
# systemd: in production `clan` is the single source of truth — it renders
# CLAN_DESTINY_BACKUPS_JOB_TIMEOUT_S (read below) together with a strictly
# LARGER unit TimeoutStartSec sized for the whole sequential job set. The unit
# timeout MUST exceed this per-job value, or the unit dies before a slow job's
# own timeout can fire. Kept conservative (6 h) so a hand-run is bounded yet a
# real large transfer is not cut short.
_DEFAULT_JOB_TIMEOUT_S = 6 * 60 * 60


def run(
    cfg: config.Config,
    action: config.BackupAction,
    only: Sequence[str] = (),
) -> None:
    # Reap dead orphaned ControlMasters before anything else runs (AR-2§1.4.2).
    channel.SshChannel.sweep_stale_masters()
    selected = _select_jobs(cfg, only)
    random.shuffle(selected)
    job_count = 0
    job_total = 0
    for name in selected:
        job_cfg = cfg.jobs_by_name[name]
        job_total += 1

        # Per-dataset lock as an explicit preflight BEFORE the job runs (AR-2§2.9).
        # Contention is "skip, don't fail": a held lock is not a failure and
        # must not email FAILED — a DISTINCT path from the per-job try/except.
        with _job_lock(job_cfg) as acquired:
            if not acquired:
                logger.warning(
                    'Job "%s" is already running (%s); skipping',
                    name,
                    job_cfg.local_path,
                )
                continue
            try:
                if _run_one_job(cfg, name, job_cfg, action):
                    job_count += 1
            except Exception as ex:
                # Per-job isolation (AR-2§2.9): an unhandled error (a failed
                # SshChannel open, a slow/unreachable OpenBao mint, a wall-clock
                # timeout, any exception in the transfer) becomes a per-job
                # FAILED email and a continue, never aborting the remaining jobs.
                logger.exception('Job "%s" failed', name)
                subject = (
                    f"{job_cfg.type.value} backup job #{name} FAILED "
                    f"({action.value})"
                )
                email.send_status_email(
                    subject,
                    None,
                    exec_log=(f"{type(ex).__name__}: {ex}",),
                )

    if job_total == 0:
        logger.info("No backups configured")
        return

    logger.info(f"{job_count}/{job_total} backup jobs ran successfully")


def _select_jobs(
    cfg: config.Config,
    only: Sequence[str],
) -> list[str]:
    if not only:
        return [
            name
            for name, job in cfg.jobs_by_name.items()
            if job.local_host == cfg.fqdn
        ]
    requested = list(only)
    unknown = [name for name in requested if name not in cfg.jobs_by_name]
    if unknown:
        raise ValueError(f"unknown job(s): {', '.join(unknown)}")
    foreign = [
        f"{name} (runs on {cfg.jobs_by_name[name].local_host})"
        for name in requested
        if cfg.jobs_by_name[name].local_host != cfg.fqdn
    ]
    if foreign:
        raise ValueError(
            f"job(s) not owned by this host ({cfg.fqdn}): {', '.join(foreign)}"
        )
    return requested


@contextlib.contextmanager
def _job_lock(job_cfg: config.BackupJob) -> Generator[bool, None, None]:
    """A per-dataset non-blocking `flock` (AR-2§2.9). systemd serialises the *unit*
    but not the *binary*, so a hand-run `dump` could otherwise race the
    timer-launched run on the same dataset and corrupt an in-flight receive. The
    lock is per local dataset/path, so independent jobs still run concurrently.
    Yields True if the lock was acquired, False on contention (the caller skips —
    contention is NOT a failure and must not email FAILED)."""
    lock_path = _lock_dir() / _lock_name(job_cfg.local_path)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as ex:
            if ex.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                yield False
                return
            raise
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _lock_dir() -> Path:
    base = utils.run_dir() / "clan-destiny-backups"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _lock_name(local_path: str) -> str:
    # A flock filename must contain no '/' (it would imply a non-existent
    # subdir and the open would fail for a dataset name like `tank/foo`) or
    # other path-significant chars (AR-2§2.9, safety #2). Map them to '_' for a
    # readable prefix, then append a hash of the ORIGINAL so two paths that
    # sanitize to the same string (e.g. `tank/foo` vs `tank_foo`) never share a
    # lock by accident.
    digest = hashlib.sha256(local_path.encode()).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", local_path)[:80]
    return f"{safe}.{digest}.lock"


def _run_one_job(
    cfg: config.Config,
    name: str,
    job_cfg: config.BackupJob,
    action: config.BackupAction,
) -> bool:
    """Run one job end-to-end; returns True iff it succeeded. Emits exactly one
    status email (the not-ready FAILED, or the run's succeeded/FAILED).

    The readiness preflight is dispatched on job type (AR-2§2.8): zfs routes to
    `ZfsBackupJob.local_dataset_ready` (a dataset name has no fstab/findmnt
    health), rsync/restic keep the tri-state `utils.check_path_health`. For
    rsync/restic the job is constructed only AFTER the path is healthy, so a
    not-ready endpoint never triggers the transport's OpenBao login; for zfs the
    job must exist to call the op-aware method.

    The whole body — including job construction (the transport's OpenBao login)
    — runs INSIDE the per-job wall-clock timeout so a black-holed OpenBao cannot
    hang the run unbounded (the hvac request timeout, ssh_ca, is the tighter
    bound; this is the coarse backstop); per-job isolation is in run() (AR-2§2.9).
    """
    # One Aborter per job: the timeout fires it and the job's transfer
    # subprocesses register their process groups with it. It is passed at
    # construction so SshChannel and the pipeline ends share this exact instance
    # (AR-2§2.9) — the job never has it swapped underneath it.
    aborter = Aborter()
    with _wall_clock_timeout(_job_timeout_s(), name, aborter):
        if job_cfg.type == config.BackupType.ZFS:
            job: BackupJob = BackupJob.from_name_and_config(
                name, cfg, aborter
            )
            assert isinstance(job, ZfsBackupJob)
            if not job.local_dataset_ready(action):
                _email_not_ready(
                    name, job_cfg, action, "local dataset does not exist"
                )
                return False
        else:
            health = asyncio.run(
                utils.check_path_health(Path(job_cfg.local_path))
            )
            if health is not utils.PathHealth.OK:
                reason = (
                    "does not exist"
                    if health is utils.PathHealth.MISSING
                    else "filesystem not mounted"
                )
                _email_not_ready(name, job_cfg, action, reason)
                return False
            job = BackupJob.from_name_and_config(name, cfg, aborter)

        with job:
            if action is config.BackupAction.DUMP:
                result: BackupResult = job.dump()
            else:
                result = job.restore()
            if result.return_code == 0:
                email.send_status_email(job.subject(status="succeeded"), result)
                return True
            email.send_status_email(job.subject(status="FAILED"), result)
            return False


def _job_timeout_s() -> int:
    raw = os.environ.get("CLAN_DESTINY_BACKUPS_JOB_TIMEOUT_S")
    if raw:
        try:
            return int(raw)
        except ValueError:
            logger.warning(
                "ignoring non-integer CLAN_DESTINY_BACKUPS_JOB_TIMEOUT_S=%r", raw
            )
    return _DEFAULT_JOB_TIMEOUT_S


@contextlib.contextmanager
def _wall_clock_timeout(
    seconds: int, name: str, aborter: Aborter
) -> Generator[None, None, None]:
    # Watchdog-Timer wall-clock bound (AR-2§2.9), NOT SIGALRM: it runs off the main
    # thread (so the orchestrator is no longer pinned to it), nests, and tears
    # the job down by killing its process groups via `aborter.abort()` rather
    # than raising at an arbitrary bytecode boundary. The main thread, blocked
    # in an Aborter wait on a now-dead child, re-raises JobTimeout when the
    # abort is complete — caught by the per-job isolation in run() for a single
    # FAILED email, exactly as the old signal did. `start`/`done` under one lock
    # make the Timer's fire and the normal-completion path mutually exclusive,
    # so a job finishing in the same instant the timer fires is not misreported
    # (and vice versa).
    message = f'job "{name}" exceeded the {seconds}s wall-clock timeout'
    state_lock = threading.Lock()
    done = False
    fired = False

    def _fire() -> None:
        nonlocal fired
        with state_lock:
            if done:
                return
            fired = True
        logger.error("%s; aborting", message)
        aborter.abort(message)

    timer = threading.Timer(seconds, _fire)
    timer.start()
    try:
        yield
    finally:
        with state_lock:
            done = True
            already_fired = fired
        timer.cancel()
        # The body can end with no Aborter call after the timer fired. The join
        # makes the abort complete before the next job starts. `state_lock` must
        # be free here: `_fire` takes it.
        timer.join()
        if already_fired:
            raise JobTimeout(message)


def _email_not_ready(
    name: str,
    job_cfg: config.BackupJob,
    action: config.BackupAction,
    reason: str,
) -> None:
    msg = (
        f'The local_path for job "{name}" {reason}: {job_cfg.local_path}'
    )
    logger.error(msg)
    subject = (
        f"{job_cfg.type.value} backup job #{name} FAILED "
        f"({action.value}, {reason})"
    )
    email.send_status_email(subject, None, exec_log=(msg,))
