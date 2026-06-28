"""The fleet-level dump/restore loop (spec §2.6, §2.8, §2.9).

A single function driven by `BackupAction` and an optional `--job` filter. The
per-type behaviour lives in the `BackupJob` subclasses; this selects jobs,
checks readiness (dispatched on job type, §2.8), and runs each job under three
hardening properties (§2.9): a per-dataset non-blocking lock (contention is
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
import shutil
import subprocess
import threading

from collections.abc import Iterator, Sequence
from pathlib import Path

from clan_destiny.backups import config, email, utils
from clan_destiny.backups.abort import Aborter, JobTimeout
from clan_destiny.backups.job import BackupJob, ZfsBackupJob
from clan_destiny.backups.result import BackupResult

logger = logging.getLogger("backups.orchestrator")

# A finite per-job wall-clock backstop (§2.9), above the SSH-level liveness
# guards (ConnectTimeout/ServerAlive*, §1.4) and below the systemd
# TimeoutStartSec (§5.4). This is only the FALLBACK for a hand-run with no
# systemd: in production `clan` is the single source of truth — it renders
# CLAN_DESTINY_BACKUPS_JOB_TIMEOUT_S (read below) together with a strictly
# LARGER unit TimeoutStartSec sized for the whole sequential job set. The unit
# timeout MUST exceed this per-job value, or the unit dies before a slow job's
# own timeout can fire. Kept conservative (6 h) so a hand-run is bounded yet a
# real large transfer is not cut short.
_DEFAULT_JOB_TIMEOUT_S = 6 * 60 * 60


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


def _select_jobs(
    cfg: config.Config,
    only: Sequence[str],
) -> list[str]:
    local = [
        name
        for name, job in cfg.jobs_by_name.items()
        if job.local_host == cfg.fqdn
    ]
    if not only:
        return local
    requested = list(only)
    unknown = [name for name in requested if name not in cfg.jobs_by_name]
    if unknown:
        raise ValueError(f"unknown job(s): {', '.join(unknown)}")
    local_set = set(local)
    return [name for name in requested if name in local_set]


def _run_dir() -> Path:
    # /run (tmpfs) in production; CLAN_DESTINY_BACKUPS_RUNDIR only so non-root
    # tests can target a writable dir (mirrors ssh_ca._run_dir / channel._run_dir).
    return Path(os.environ.get("CLAN_DESTINY_BACKUPS_RUNDIR", "/run"))


def _lock_dir() -> Path:
    base = _run_dir() / "clan-destiny-backups"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _lock_name(local_path: str) -> str:
    # A flock filename must contain no '/' (it would imply a non-existent
    # subdir and the open would fail for a dataset name like `tank/foo`) or
    # other path-significant chars (§2.9, safety #2). Map them to '_' for a
    # readable prefix, then append a hash of the ORIGINAL so two paths that
    # sanitize to the same string (e.g. `tank/foo` vs `tank_foo`) never share a
    # lock by accident.
    digest = hashlib.sha256(local_path.encode()).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", local_path)[:80]
    return f"{safe}.{digest}.lock"


@contextlib.contextmanager
def _job_lock(job_cfg: config.BackupJob) -> Iterator[bool]:
    """A per-dataset non-blocking `flock` (§2.9). systemd serialises the *unit*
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


@contextlib.contextmanager
def _wall_clock_timeout(
    seconds: int, name: str, aborter: Aborter
) -> Iterator[None]:
    # Watchdog-Timer wall-clock bound (§2.9), NOT SIGALRM: it runs off the main
    # thread (so the orchestrator is no longer pinned to it), nests, and tears
    # the job down by killing its process groups via `aborter.abort()` rather
    # than raising at an arbitrary bytecode boundary. The main thread, blocked
    # in an Aborter wait on a now-dead child, re-raises JobTimeout — caught by
    # the per-job isolation in run() for a single FAILED email, exactly as the
    # old signal did. `start`/`done` under one lock make the Timer's fire and
    # the normal-completion path mutually exclusive, so a job finishing in the
    # same instant the timer fires is not misreported (and vice versa).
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


def _run_one_job(
    cfg: config.Config,
    name: str,
    job_cfg: config.BackupJob,
    action: config.BackupAction,
) -> bool:
    """Run one job end-to-end; returns True iff it succeeded. Emits exactly one
    status email (the not-ready FAILED, or the run's succeeded/FAILED).

    The readiness preflight is dispatched on job type (§2.8): zfs routes to
    `ZfsBackupJob.local_dataset_ready` (a dataset name has no fstab/findmnt
    health), rsync/restic keep the tri-state `utils.check_path_health`. For
    rsync/restic the job is constructed only AFTER the path is healthy, so a
    not-ready endpoint never triggers the transport's OpenBao login; for zfs the
    job must exist to call the op-aware method.

    The whole body — including job construction (the transport's OpenBao login)
    — runs INSIDE the per-job wall-clock timeout so a black-holed OpenBao cannot
    hang the run unbounded (the hvac request timeout, ssh_ca, is the tighter
    bound; this is the coarse backstop); per-job isolation is in run() (§2.9).
    """
    # One Aborter per job: the timeout fires it and the job's transfer
    # subprocesses register their process groups with it. It is passed at
    # construction so SshChannel and the pipeline ends share this exact instance
    # (§2.9) — the job never has it swapped underneath it.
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


def _sweep_stale_masters() -> None:
    """Reap ONLY provably-dead orphaned ControlMaster sockets at startup
    (§1.4.2). A SIGKILL (OOM killer, `systemctl kill -s KILL`) skips
    SshChannel.__exit__, leaving a `clan-destiny-backups-ctl*` dir whose
    backgrounded master can survive holding a live root-principal transport.

    Because the job lock is per-DATASET, several `clan-destiny-backups`
    invocations legitimately run concurrently, each with its OWN live control
    socket — so this must NEVER blanket-wipe (safety #3). It acts only on a
    socket that FAILS `ssh -O check` (a dead master) and leaves every live
    socket untouched: a live socket is either a concurrent run (must keep) or a
    live orphan (bounded by ControlPersist/ServerAlive, §1.4). A dir without a
    socket (a crash before socket creation, or a concurrent run mid-setup) is
    also left alone. Best-effort; never raises into the run.
    """
    for ctl_dir in _run_dir().glob("clan-destiny-backups-ctl*"):
        if not ctl_dir.is_dir():
            continue
        socket = ctl_dir / "ctl.sock"
        if not socket.exists():
            continue  # mid-setup or pre-socket crash — not a live credential
        # `-O check` queries the control socket directly (no network); the host
        # arg is vestigial when -S is explicit. A non-zero exit => dead master.
        alive = (
            subprocess.call(
                ["ssh", "-F", "none", "-S", str(socket), "-O", "check", "localhost"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            == 0
        )
        if alive:
            continue  # concurrent run or bounded live orphan — leave it
        subprocess.call(
            ["ssh", "-F", "none", "-S", str(socket), "-O", "exit", "localhost"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(ctl_dir, ignore_errors=True)


def run(
    cfg: config.Config,
    action: config.BackupAction,
    only: Sequence[str] = (),
) -> None:
    _sweep_stale_masters()  # reap dead orphaned ControlMasters (§1.4.2)
    selected = _select_jobs(cfg, only)
    random.shuffle(selected)
    job_count = 0
    job_total = 0
    for name in selected:
        job_cfg = cfg.jobs_by_name[name]
        job_total += 1

        # Per-dataset lock as an explicit preflight BEFORE the job runs (§2.9).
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
                # Per-job isolation (§2.9): an unhandled error (a failed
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
