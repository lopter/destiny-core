"""The fleet-level dump/restore loop (spec §2.6).

A single function driven by `BackupAction` and an optional `--job` filter,
replacing the old `dump.run`. The per-type behaviour lives in the
`BackupJob` subclasses; this only selects jobs, checks mounts, runs each job
under its RAII context manager, and emails the status.
"""

import asyncio
import logging
import random

from collections.abc import Sequence
from pathlib import Path

from clan_destiny.backups import config, email, utils
from clan_destiny.backups.job import BackupJob
from clan_destiny.backups.result import BackupResult

logger = logging.getLogger("backups.orchestrator")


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


def run(
    cfg: config.Config,
    action: config.BackupAction,
    only: Sequence[str] = (),
) -> None:
    selected = _select_jobs(cfg, only)
    random.shuffle(selected)
    job_count = 0
    job_total = 0
    for name in selected:
        job_cfg = cfg.jobs_by_name[name]
        job_total += 1

        health = asyncio.run(
            utils.check_path_health(Path(job_cfg.local_path))
        )
        if health is not utils.PathHealth.OK:
            reason = (
                "does not exist"
                if health is utils.PathHealth.MISSING
                else "filesystem not mounted"
            )
            msg = (
                f'The local_path for job "{name}" {reason}: '
                f"{job_cfg.local_path}"
            )
            logger.error(msg)
            subject = (
                f"{job_cfg.type.value} backup job #{name} FAILED "
                f"({action.value}, {reason})"
            )
            email.send_status_email(subject, None, exec_log=(msg,))
            continue

        with BackupJob.from_name_and_config(name, cfg) as job:
            if action is config.BackupAction.DUMP:
                result: BackupResult = job.dump()
            else:
                result = job.restore()
            if result.return_code == 0:
                subject = job.subject(status="succeeded")
                job_count += 1
            else:
                subject = job.subject(status="FAILED")
            email.send_status_email(subject, result)

    if job_total == 0:
        logger.info("No backups configured")
        return

    logger.info(f"{job_count}/{job_total} backup jobs ran successfully")
