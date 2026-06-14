"""Unit tests for the orchestrator job selection and the status email
(spec §2.6, §2.7). No bao/sshd; the email falls back to logging when no
local SMTP server is reachable.
"""

import pytest

from pathlib import Path

from clan_destiny.backups import config, email, orchestrator
from clan_destiny.backups.result import BackupResult

FQDN = "h.test"


def _cfg(**jobs: config.BackupJob) -> config.Config:
    # _select_jobs only reads `fqdn` and `jobs_by_name`; bypass the model's
    # cross-field `ssh required` validator (which is covered in test_config)
    # so these pure selection tests need not build a real SSH/OpenBao block.
    return config.Config.model_construct(
        fqdn=FQDN, jobs_by_name=dict(jobs), restic=None, ssh=None
    )


def _rsync(local_host: str, remote_host: str) -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RSYNC,
        direction=config.BackupDirection.PUSH,
        local_host=local_host,
        local_path="/srv/data",
        remote_host=remote_host,
        remote_path="/backups/data",
    )


def test_select_local_jobs_only() -> None:
    cfg = _cfg(
        mine=_rsync(FQDN, "peer"),
        theirs=_rsync("other", "peer"),
    )
    assert orchestrator._select_jobs(cfg, []) == ["mine"]


def test_select_intersects_with_filter() -> None:
    cfg = _cfg(
        a=_rsync(FQDN, "peer"),
        b=_rsync(FQDN, "peer"),
    )
    assert orchestrator._select_jobs(cfg, ["b"]) == ["b"]


def test_select_unknown_job_is_error() -> None:
    cfg = _cfg(a=_rsync(FQDN, "peer"))
    with pytest.raises(ValueError, match="unknown job"):
        orchestrator._select_jobs(cfg, ["nope"])


def test_select_filter_excludes_non_local() -> None:
    # A known but non-local job filtered for explicitly is simply not run.
    cfg = _cfg(theirs=_rsync("other", "peer"))
    assert orchestrator._select_jobs(cfg, ["theirs"]) == []


def test_email_tolerates_missing_capture_files(tmp_path: Path) -> None:
    # result.run is always present but its capture files may not exist (the
    # transfer never ran). send_status_email must not raise.
    result = BackupResult(tmp_path)
    result.log.append("aborted before transfer")
    email.send_status_email("subject", result)  # must not raise


def test_email_attaches_present_captures(tmp_path: Path) -> None:
    result = BackupResult(tmp_path)
    with result.run.tmp_capture_files():
        assert result.run.stdout is not None
        result.run.stdout.write(b"hello output")
    result.run.returncode = 0
    email.send_status_email("subject", result)  # must not raise


def test_email_unran_job(tmp_path: Path) -> None:
    # result is None: the job could not run (e.g. unmounted filesystem).
    email.send_status_email("subject", None, exec_log=["not mounted"])
