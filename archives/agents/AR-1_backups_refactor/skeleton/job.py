# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for clan_destiny/backups/job.py (spec §2.3-§2.6).

BackupJob becomes the spine: a single-use RAII context manager with one generic
action runner (`_run`) shared by dump() and restore(). Subclasses implement the
transfer via `_dump`/`_restore`. Bodies that are mechanical (subprocess capture,
restic script emission) are summarised; the load-bearing logic (RAII, hook
ordering, pre-hook path resolution, exit-code translation) is spelled out.
"""

import errno
import logging
import os
import socket
import subprocess

from pathlib import Path
from typing import Self, override

from clan_destiny.backups import config, ssh_ca
from clan_destiny.backups.result import BackupResult, ProcessResult
from clan_destiny.backups.rsync import RsyncCommands

logger = logging.getLogger("backups.job")


# BackupAction lives in config.py (next to BackupType/BackupDirection) so that
# rsync.py and job.py can both import it without a job<->rsync import cycle
# (spec §2.3); re-exported here for convenience.
BackupAction = config.BackupAction


class BackupJob:
    def __init__(self, name: str, type: config.BackupType, job: config.BackupJob) -> None:
        self.name = name
        self.type = type
        self._job = job  # the validated config.BackupJob (hooks, paths, direction)
        self._tmp_dir: Path | None = None
        self._result: BackupResult | None = None
        self._invalidated = False

    # ---- construction -------------------------------------------------------

    @classmethod
    def from_name_and_config(cls, name: str, cfg: config.Config) -> "BackupJob":
        # Same dispatch as dump/job.py:66-102 but WITHOUT tmp_dir; the subclasses
        # capture the bits of `cfg`/`job` they need (ssh config, restic config).
        job = cfg.jobs_by_name[name]
        if job.type == config.BackupType.RSYNC:
            assert job.remote_host is not None and job.remote_path is not None
            assert cfg.ssh is not None
            return RsyncBackupJob(name, job, cfg.ssh)
        if job.type == config.BackupType.RESTIC_B2:
            assert cfg.restic is not None
            return ResticB2BackupJob(name, job, cfg.restic)
        raise ValueError(f"{name} has unknown job type {job.type.value}")

    # ---- RAII (spec §2.4.1) -------------------------------------------------

    def __enter__(self) -> Self:
        if self._invalidated:
            raise RuntimeError("BackupJob already used")
        # tmpfs is not required for the job dir (only for secrets, §4.3); use the
        # system temp dir. resolve(strict=True) so is_relative_to checks are sound.
        import tempfile
        self._tmp_dir = Path(tempfile.mkdtemp(suffix=self.name, prefix="backups")).resolve(strict=True)
        self._result = BackupResult(self._tmp_dir)
        return self

    def __exit__(self, *exc: object) -> None:
        import shutil
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
        self._tmp_dir = None
        self._result = None
        self._invalidated = True

    # ---- public API ---------------------------------------------------------

    def dump(self) -> BackupResult:
        return self._run(BackupAction.DUMP)

    def restore(self) -> BackupResult:
        return self._run(BackupAction.RESTORE)

    # ---- subclass extension points -----------------------------------------

    def _dump(self, local_path: Path) -> None:
        raise NotImplementedError

    def _restore(self, local_path: Path) -> None:
        raise NotImplementedError

    def subject(self, status: str) -> str:
        raise NotImplementedError

    # ---- generic runner (spec §2.4.2, §2.5) ---------------------------------

    def _log_failure(self, msg: str) -> BackupResult:
        assert self._result is not None
        self._result.log.append(msg)
        logger.error(f"{self.name}: {msg}")
        return self._result

    def _hook_for(self, action: BackupAction, when: str) -> str | None:
        # when in {"pre", "post"}; returns the configured AbsolutePath or None.
        attr = f"{when}_{action.value}_command"  # e.g. pre_dump_command
        return getattr(self._job, attr)

    def _run(self, action: BackupAction) -> BackupResult:
        assert self._tmp_dir is not None and self._result is not None
        result = self._result
        configured = Path(self._job.local_path)

        pre = self._hook_for(action, "pre")
        if pre is None:
            local_path = configured
        else:
            new_path = self._run_pre_hook(action, pre)
            status = result.pre_hook.returncode if result.pre_hook else None
            if status:
                return self._log_failure(f"`{pre}` (pre-{action.value}) failed and returned {status}")
            if new_path is None:
                local_path = configured
            else:
                try:
                    new_path = new_path.resolve(strict=True)
                except OSError as ex:
                    return self._log_failure(f"Couldn't resolve the path from the pre-{action.value} hook: {ex}")
                try:
                    configured_resolved = configured.resolve(strict=True)
                except OSError as ex:
                    return self._log_failure(f"Couldn't resolve `local_path`: {ex}")
                inside_local = new_path.is_relative_to(configured_resolved)
                inside_tmp = new_path.is_relative_to(self._tmp_dir) and new_path != self._tmp_dir
                if not inside_local and not inside_tmp:
                    return self._log_failure(
                        f"the pre-{action.value} hook path must be under local_path or tmp_dir, got {new_path}"
                    )
                local_path = new_path

        # The transfer itself (subclass), capturing into result.run.
        if action is BackupAction.DUMP:
            self._dump(local_path)
        else:
            self._restore(local_path)

        post = self._hook_for(action, "post")
        if post is not None:
            ok = (result.run.returncode == 0)
            # local_path is the resolved transfer path (configured, or the
            # pre-hook's override per §2.5.1) so a cleanup post-hook sees what
            # was actually dumped/restored.
            self._run_post_hook(action, post, local_path, ok)

        return result

    def _hook_env(self, action: BackupAction, local_path: Path,
                  run_status: str | None = None) -> dict[str, str]:
        assert self._tmp_dir is not None
        env = os.environ.copy()
        env["CLAN_DESTINY_BACKUPS_JOB"] = self.name
        env["CLAN_DESTINY_BACKUPS_ACTION"] = action.value
        env["CLAN_DESTINY_BACKUPS_LOCAL_PATH"] = str(local_path)
        env["CLAN_DESTINY_BACKUPS_TMP_DIR"] = str(self._tmp_dir)
        if run_status is not None:
            env["CLAN_DESTINY_BACKUPS_RUN_STATUS"] = run_status
        return env

    def _run_pre_hook(self, action: BackupAction, command: str) -> Path | None:
        assert self._tmp_dir is not None and self._result is not None
        pr = ProcessResult(self._tmp_dir, "pre-hook")
        self._result.pre_hook = pr
        with pr.tmp_capture_files():
            try:
                # A pre-hook gets the configured local_path; the resolved path is
                # not known yet (the pre-hook is what may produce it).
                pr.returncode = subprocess.call([command], stdout=pr.stdout, stderr=pr.stderr,
                                                 env=self._hook_env(action, Path(self._job.local_path)))
            except FileNotFoundError:
                pr.returncode = 127
                return None
            except (PermissionError, OSError) as ex:
                pr.returncode = 126 if isinstance(ex, PermissionError) or getattr(ex, "errno", None) == errno.EACCES else 127
                return None
        # Read the (gzipped) captured stdout back to learn the new path.
        printed = _read_gzip_text(pr.stdout_fname).strip()
        return Path(printed) if printed else None

    def _run_post_hook(self, action: BackupAction, command: str, local_path: Path, ok: bool) -> None:
        assert self._tmp_dir is not None and self._result is not None
        pr = ProcessResult(self._tmp_dir, "post-hook")
        self._result.post_hook = pr
        with pr.tmp_capture_files():
            try:
                pr.returncode = subprocess.call(
                    [command], stdout=pr.stdout, stderr=pr.stderr,
                    env=self._hook_env(action, local_path, "ok" if ok else "failed"))
            except FileNotFoundError:
                pr.returncode = 127
            except (PermissionError, OSError) as ex:
                pr.returncode = 126 if isinstance(ex, PermissionError) or getattr(ex, "errno", None) == errno.EACCES else 127


class RsyncBackupJob(BackupJob):
    def __init__(self, name: str, job: config.BackupJob, ssh_config: config.SSH) -> None:
        super().__init__(name, config.BackupType.RSYNC, job)
        assert job.remote_host is not None and job.remote_path is not None
        self.remote_host = job.remote_host
        self.remote_path = job.remote_path
        self.direction = job.direction
        self._ssh = ssh_config
        self.ssh_ca = ssh_ca.Client(ssh_config)
        self.private_key = ssh_config.private_key

    @override
    def _dump(self, local_path: Path) -> None:
        self._transfer(BackupAction.DUMP, local_path)

    @override
    def _restore(self, local_path: Path) -> None:
        self._transfer(BackupAction.RESTORE, local_path)

    def _transfer(self, action: BackupAction, local_path: Path) -> None:
        # See §3.5 for the action × direction -> client sender/receiver matrix
        # that selects src/dst. The client mints a JIT cert (force-command is
        # fixed by the role, §3.1) and runs rsync with --rsync-path carrying the
        # base64 request marker (§3.6). Captures into self._result.run.
        assert self._result is not None and self._tmp_dir is not None
        commander = RsyncCommands(self.remote_host, str(local_path), self.remote_path)
        cert_id = f"{socket.gethostname()}-{action.value}-{self.name}"
        with self.ssh_ca.issue_cert(cert_id) as certificate, self._result.run.tmp_capture_files():
            cmd = commander.mirror_copy(action, self.direction, self.private_key, certificate,
                                        job_name=self.name)
            self._result.log.append("INFO: rsync command: {}".format(" ".join(cmd)))
            try:
                subprocess.check_call(cmd, stdout=self._result.run.stdout, stderr=self._result.run.stderr)
            except subprocess.CalledProcessError as ex:
                self._result.log.append(f"ERROR: rsync failed:\n\n{ex}")
                self._result.run.returncode = ex.returncode
            else:
                self._result.run.returncode = 0

    @override
    def subject(self, status: str) -> str:
        return (f"{self.type.value} backup job #{self.name} {status} "
                f"({self.direction.value} by {socket.gethostname()})")


class ResticB2BackupJob(BackupJob):
    # Constructor captures restic details (config.Restic) like dump/job.py:220-240.
    # _dump renders+runs the restic dump script (dump/job.py:242-295); _restore
    # absorbs the old restore command body (restore/__init__.py:55-81) writing to
    # local_path. Captures into self._result.run. subject() as dump/job.py:297-304.
    ...


def _read_gzip_text(path: Path) -> str:
    import gzip
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fp:
            return fp.read()
    except OSError:
        return ""
