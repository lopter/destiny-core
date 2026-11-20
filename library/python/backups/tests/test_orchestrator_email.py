# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the orchestrator job selection and the status email
(spec AR-1§2.6, AR-1§2.7). No bao/sshd. The suite-wide `_block_real_smtp` autouse
guard (conftest.py) makes smtplib.SMTP unusable, so no test ever contacts a
real MTA regardless of the host; tests that inspect a sent message stub
smtplib.SMTP themselves via `_capture_sent`.
"""

import smtplib

import pytest

from collections.abc import Sequence
from pathlib import Path

from dobles import expect, InstanceDouble  # type: ignore[import-untyped]
from email import message_from_string

from clan_destiny.backups import config, email, orchestrator
from clan_destiny.backups.result import BackupResult

FQDN = "h.test"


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


def test_select_filter_rejects_non_local() -> None:
    # The config lists every job of the fleet, so a foreign name is found. To
    # drop it would exit 0 after doing nothing, so it must raise and name the
    # owner.
    cfg = _cfg(theirs=_rsync("other", "peer"))
    with pytest.raises(ValueError, match=r"theirs \(runs on other\)"):
        orchestrator._select_jobs(cfg, ["theirs"])


def test_select_filter_reports_every_foreign_job() -> None:
    # A repeated --job must report all of its bad names at once, not only the
    # first one.
    cfg = _cfg(
        mine=_rsync(FQDN, "peer"),
        theirs=_rsync("other", "peer"),
        hers=_rsync("third", "peer"),
    )
    with pytest.raises(ValueError) as excinfo:
        orchestrator._select_jobs(cfg, ["theirs", "mine", "hers"])
    message = str(excinfo.value)
    assert "theirs (runs on other)" in message
    assert "hers (runs on third)" in message
    assert FQDN in message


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


def test_email_unran_job() -> None:
    # result is None: the job could not run (e.g. unmounted filesystem).
    raw = _capture_sent(None, "subject", exec_log=["not mounted"])
    body = _text_body(raw)
    assert "not mounted" in body
    assert "The backup job could not run." in body


def test_email_subject_passthrough(tmp_path: Path) -> None:
    result = BackupResult(tmp_path)
    result.log.append("ok")
    subject = "rsync backup job #etke succeeded (push by ashpool)"
    raw = _capture_sent(result, subject)
    assert message_from_string(raw)["Subject"] == subject


def test_email_body_has_no_source_path_footer(tmp_path: Path) -> None:
    # Regression guard for the removed `__file__` footer that leaked the
    # module's filesystem path into every status email.
    result = BackupResult(tmp_path)
    result.log.append("ok")
    body = _text_body(_capture_sent(result, "subject"))
    assert "email.py" not in body
    assert email.__file__ not in body
    assert "/clan_destiny/backups/" not in body
    # The signature names the host instead, with no path leak.
    assert "clan-destiny-backups on " in body


def _capture_sent(
    result: BackupResult | None,
    subject: str,
    exec_log: Sequence[str] | None = None,
) -> str:
    """Run send_status_email with smtplib.SMTP stubbed; return the raw
    message string handed to sendmail (the actually-sent bytes)."""
    sent: list[str] = []
    smtp = InstanceDouble("smtplib.SMTP")
    expect(smtplib).SMTP.with_args("localhost").and_return(smtp).once()

    def capture(from_addr: str, to_addr: str, msg: str) -> dict[str, object]:
        sent.append(msg)
        return {}

    expect(smtp).sendmail.and_return_result_of(capture).once()
    email.send_status_email(subject, result, exec_log=exec_log)
    assert len(sent) == 1
    return sent[0]


def _text_body(raw: str) -> str:
    for part in message_from_string(raw).walk():
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True)
            assert isinstance(payload, bytes)
            return payload.decode()
    raise AssertionError("no text/plain part")
