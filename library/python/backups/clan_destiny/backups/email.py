# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Status email for a backup job (spec AR-1§2.7).

Moved from `dump/__init__.py:45-104`. It attaches the gzipped capture files
of every present `ProcessResult` (`pre_hook`, `run`, `post_hook`), each named
after its stem, and uses `BackupResult.log` for the execution-log body.
"""

import email.mime.application
import email.mime.multipart
import email.mime.text
import gzip
import logging
import os
import smtplib
import socket

from collections.abc import Sequence
from pathlib import Path

from clan_destiny.backups.result import BackupResult, ProcessResult

logger = logging.getLogger("backups.email")


def _attach_capture(
    status_email: email.mime.multipart.MIMEMultipart,
    fname: Path,
) -> None:
    try:
        with open(fname, "rb") as fp:
            data = fp.read()
    except OSError:
        # A stage whose capture file was never created (e.g. the transfer
        # never ran because a pre-hook aborted) simply has nothing to attach.
        return
    if len(data) == 0:
        return
    mime_logfile = email.mime.application.MIMEApplication(data, "gzip")
    mime_logfile.add_header(
        "Content-Disposition",
        "attachment",
        filename=os.path.basename(fname),
    )
    status_email.attach(mime_logfile)


def _log_capture(label: str, fname: Path) -> None:
    logger.warning(f"==== {label} ====")
    try:
        with gzip.open(fname, "rt", encoding="utf-8") as fp:
            for line in fp:
                logger.warning(line.strip())
    except OSError as ex:
        logger.warning(f"(could not read {fname}: {ex})")
    logger.warning("================")


def send_status_email(
    subject: str,
    result: BackupResult | None,
    exec_log: Sequence[str] | None = None,
) -> None:
    """Send the status email for a job.

    When `result` is None the job could not run (e.g. an unmounted
    filesystem); `exec_log` then carries the human-readable reason.
    """
    log: Sequence[str] = result.log if result is not None else (exec_log or ())
    captures: list[ProcessResult] = (
        result.process_results() if result is not None else []
    )

    status_email = email.mime.multipart.MIMEMultipart()
    status_email["From"] = status_email["To"] = from_addr = to_addr = "root"
    status_email["Subject"] = subject
    body_parts = ["Execution log:\n\n{}".format("\n".join(log))]
    if captures:
        for capture in captures:
            for fname in (capture.stdout_fname, capture.stderr_fname):
                _attach_capture(status_email, fname)
    else:
        body_parts.append("\nThe backup job could not run.")
    # Signature: name the sending host (complements the subject); never the
    # source path of this module, which leaks the deploy/checkout location.
    host = socket.gethostname()
    body_parts.append(f"\n-- \nclan-destiny-backups on {host}\n")
    status_email.attach(
        email.mime.text.MIMEText("\n".join(body_parts), "plain", "utf-8")
    )

    try:
        smtpc = smtplib.SMTP("localhost")
        errs = smtpc.sendmail(from_addr, to_addr, status_email.as_string())
        assert errs == {}
        return
    except Exception as ex:
        logger.warning(f"Couldn't send email to {to_addr}: {ex}")

    logger.warning(subject)
    if len(log) > 0:
        logger.warning("=== exec log ===")
        for line in log:
            logger.warning(line)
        logger.warning("================")
    for capture in captures:
        _log_capture(f"{capture.stem} stdout", capture.stdout_fname)
        _log_capture(f"{capture.stem} stderr", capture.stderr_fname)
