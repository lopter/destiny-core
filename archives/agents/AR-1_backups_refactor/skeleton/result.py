# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for clan_destiny/backups/result.py (spec §2.2).

Factors the single-process capture machinery out of the old BackupResult
(dump/job.py:19-52) into ProcessResult, and makes BackupResult an aggregate over
a job's pre-hook / transfer / post-hook lifecycle.
"""

import contextlib
import logging
import subprocess

from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, IO

logger = logging.getLogger("backups.result")


class ProcessResult:
    """Captured stdout/stderr (gzipped) and the return code of one subprocess."""

    def __init__(self, tmp_dir: Path, stem: str) -> None:
        self.stem: str = stem
        self.stdout_fname: Path = tmp_dir / f"{stem}-stdout.gz"
        self.stderr_fname: Path = tmp_dir / f"{stem}-stderr.gz"
        self.returncode: int | None = None
        self.stdout: IO[bytes] | None = None
        self.stderr: IO[bytes] | None = None

    @classmethod
    def _call_gzip(cls, stdout: BinaryIO) -> subprocess.Popen[bytes]:
        # Verbatim from dump/job.py:30-32.
        return subprocess.Popen(("gzip", "--best", "-c"), stdin=subprocess.PIPE, stdout=stdout)

    @contextlib.contextmanager
    def tmp_capture_files(self) -> Iterator[None]:
        # Verbatim shape from dump/job.py:34-52, but per-process (uses self.stem
        # filenames). Opens both capture files, pipes each through gzip, exposes
        # self.stdout / self.stderr as the gzip stdin handles, flushes on exit.
        ...


class BackupResult:
    """Aggregate result for one BackupJob lifecycle."""

    def __init__(self, tmp_dir: Path) -> None:
        self.tmp_dir: Path = tmp_dir
        self.run: ProcessResult = ProcessResult(tmp_dir, "run")
        self.pre_hook: ProcessResult | None = None
        self.post_hook: ProcessResult | None = None
        self.log: list[str] = []

    @property
    def return_code(self) -> int:
        """First non-zero return code across the lifecycle, else 0.

        A failed hook fails the whole job. None (a stage that never ran) is
        treated as success for that stage.
        """
        for stage in (self.pre_hook, self.run, self.post_hook):
            if stage is not None and stage.returncode:
                return stage.returncode
        return 0

    def process_results(self) -> list[ProcessResult]:
        """Every stage that actually ran, for email attachment (spec §2.7)."""
        return [s for s in (self.pre_hook, self.run, self.post_hook) if s is not None]
