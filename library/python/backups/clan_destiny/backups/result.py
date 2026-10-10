# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Per-process and per-job result aggregates (spec AR-1§2.2).

`ProcessResult` owns the gzip-into-tempfile capture machinery for one
subprocess; `BackupResult` aggregates the pre-hook / transfer / post-hook
results of one `BackupJob` lifecycle.
"""

import contextlib
import logging
import subprocess

from collections.abc import Generator
from pathlib import Path
from typing import BinaryIO, IO

logger = logging.getLogger("backups.result")


class ProcessResult:
    """Captured stdout/stderr (gzipped) and return code of one subprocess."""

    def __init__(self, tmp_dir: Path, stem: str) -> None:
        self.stem: str = stem
        self.stdout_fname: Path = tmp_dir / f"{stem}-stdout.gz"
        self.stderr_fname: Path = tmp_dir / f"{stem}-stderr.gz"
        self.returncode: int | None = None
        self.stdout: IO[bytes] | None = None
        self.stderr: IO[bytes] | None = None

    @classmethod
    def _call_gzip(cls, stdout: BinaryIO) -> subprocess.Popen[bytes]:
        gzip_cmd = ("gzip", "--best", "-c")
        return subprocess.Popen(
            gzip_cmd, stdin=subprocess.PIPE, stdout=stdout
        )

    @contextlib.contextmanager
    def tmp_capture_files(self) -> Generator[None, None, None]:
        with (
            self.stdout_fname.open("wb") as ofp,
            self.stderr_fname.open("wb") as efp,
        ):
            gzip_stdout: subprocess.Popen[bytes] = self._call_gzip(ofp)
            gzip_stderr: subprocess.Popen[bytes] = self._call_gzip(efp)
            self.stdout = gzip_stdout.stdin
            self.stderr = gzip_stderr.stdin
            yield
            assert self.stdout is not None
            assert self.stderr is not None
            self.stdout.close()
            self.stderr.close()
            if (rc := gzip_stdout.wait()) > 0:
                logger.warning(
                    f"gzip for {self.stem} stdout exited abnormally "
                    f"(status={rc})"
                )
            if (rc := gzip_stderr.wait()) > 0:
                logger.warning(
                    f"gzip for {self.stem} stderr exited abnormally "
                    f"(status={rc})"
                )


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
        """Every stage that actually ran, for email attachment (AR-1§2.7)."""
        return [
            s
            for s in (self.pre_hook, self.run, self.post_hook)
            if s is not None
        ]
