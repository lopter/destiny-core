"""BackupJob: the program spine (spec §2.3-§2.6).

A `BackupJob` is a single-use RAII context manager with one generic action
runner (`_run`) shared by `dump()` and `restore()`. Subclasses implement the
transfer via `_dump`/`_restore`. The load-bearing logic (RAII, hook ordering,
pre-hook stdout path resolution + containment, exit-code translation) lives
here; per-type transfer knowledge lives in the subclasses.
"""

import errno
import gzip
import logging
import os
import shlex
import shutil
import socket
import subprocess
import tempfile

from pathlib import Path
from typing import Self, override

from clan_destiny.backups import config, rsync, ssh_ca
from clan_destiny.backups.result import BackupResult, ProcessResult
from clan_destiny.backups.rsync import RsyncCommands

logger = logging.getLogger("backups.job")


# BackupAction lives in config.py (next to BackupType/BackupDirection) so
# rsync.py and job.py can both import it without a job<->rsync import cycle
# (spec §2.3); re-exported here for convenience.
BackupAction = config.BackupAction


def _read_gzip_text(path: Path) -> str:
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fp:
            return fp.read()
    except OSError:
        return ""


class BackupJob:
    def __init__(
        self,
        name: str,
        type: config.BackupType,
        job: config.BackupJob,
    ) -> None:
        self.name = name
        self.type = type
        self._job = job
        self._tmp_dir: Path | None = None
        self._result: BackupResult | None = None
        self._invalidated = False

    # ---- construction ---------------------------------------------------

    @classmethod
    def from_name_and_config(
        cls,
        name: str,
        cfg: config.Config,
    ) -> "BackupJob":
        job = cfg.jobs_by_name[name]
        if job.type == config.BackupType.RSYNC:
            assert job.remote_host is not None
            assert job.remote_path is not None
            assert cfg.ssh is not None
            return RsyncBackupJob(name, job, cfg.ssh)
        if job.type == config.BackupType.RESTIC_B2:
            assert cfg.restic is not None
            return ResticB2BackupJob(name, job, cfg.restic)
        raise ValueError(f"{name} has unknown job type {job.type.value}")

    # ---- RAII (spec §2.4.1) ---------------------------------------------

    def __enter__(self) -> Self:
        if self._invalidated:
            raise RuntimeError("BackupJob already used")
        # The job dir holds only capture files and rendered scripts (secret
        # material lives under /run, §4.3). resolve(strict=True) keeps the
        # later is_relative_to containment checks sound (§2.5.1).
        self._tmp_dir = Path(
            tempfile.mkdtemp(suffix=self.name, prefix="backups")
        ).resolve(strict=True)
        self._result = BackupResult(self._tmp_dir)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
        self._tmp_dir = None
        self._result = None
        self._invalidated = True

    # ---- public API -----------------------------------------------------

    def dump(self) -> BackupResult:
        return self._run(BackupAction.DUMP)

    def restore(self) -> BackupResult:
        return self._run(BackupAction.RESTORE)

    # ---- subclass extension points --------------------------------------

    def _dump(self, local_path: Path) -> None:
        raise NotImplementedError

    def _restore(self, local_path: Path) -> None:
        raise NotImplementedError

    def subject(self, status: str) -> str:
        raise NotImplementedError

    def render_interactive_scripts(
        self,
        dest: Path,
        *,
        config_path: Path,
    ) -> None:
        raise NotImplementedError

    # ---- generic runner (spec §2.4.2, §2.5) -----------------------------

    def _log_failure(self, msg: str) -> BackupResult:
        assert self._result is not None
        self._result.log.append(msg)
        logger.error(f"{self.name}: {msg}")
        # A logged abort (a failed/aborted hook, an out-of-bounds pre-hook
        # path, an unresolvable path) IS a job failure: surface it through
        # BackupResult.return_code even when no stage set a non-zero code
        # (e.g. a pre-hook that exits 0 but prints an escaping path). Only
        # set it if the run stage has not already recorded a code, so a real
        # subprocess return code is never masked.
        if self._result.run.returncode is None:
            self._result.run.returncode = 1
        return self._result

    def _hook_for(self, action: BackupAction, when: str) -> str | None:
        # when in {"pre", "post"}; returns the configured AbsolutePath/None.
        attr = f"{when}_{action.value}_command"  # e.g. pre_dump_command
        value: str | None = getattr(self._job, attr)
        return value

    def _resolve_local_path(
        self,
        action: BackupAction,
        new_path: Path,
    ) -> Path | None:
        assert self._tmp_dir is not None
        configured = Path(self._job.local_path)
        try:
            resolved = new_path.resolve(strict=True)
        except OSError as ex:
            self._log_failure(
                f"Couldn't resolve the path from the pre-{action.value} "
                f"hook: {ex}"
            )
            return None
        try:
            configured_resolved = configured.resolve(strict=True)
        except OSError as ex:
            self._log_failure(f"Couldn't resolve `local_path`: {ex}")
            return None
        inside_local = resolved.is_relative_to(configured_resolved)
        inside_tmp = (
            resolved.is_relative_to(self._tmp_dir) and resolved != self._tmp_dir
        )
        if not inside_local and not inside_tmp:
            self._log_failure(
                f"the pre-{action.value} hook path must be under local_path "
                f"or tmp_dir, got {resolved}"
            )
            return None
        return resolved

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
                return self._log_failure(
                    f"`{pre}` (pre-{action.value}) failed and returned {status}"
                )
            if new_path is None:
                local_path = configured
            else:
                resolved = self._resolve_local_path(action, new_path)
                if resolved is None:
                    return result
                local_path = resolved

        # The transfer itself (subclass), capturing into result.run.
        if action is BackupAction.DUMP:
            self._dump(local_path)
        else:
            self._restore(local_path)

        post = self._hook_for(action, "post")
        if post is not None:
            ok = result.run.returncode == 0
            # local_path is the resolved transfer path (configured, or the
            # pre-hook's override per §2.5.1) so a cleanup post-hook sees
            # what was actually dumped/restored.
            self._run_post_hook(action, post, local_path, ok)

        return result

    def _hook_env(
        self,
        action: BackupAction,
        local_path: Path,
        run_status: str | None = None,
    ) -> dict[str, str]:
        assert self._tmp_dir is not None
        env = os.environ.copy()
        env["CLAN_DESTINY_BACKUPS_JOB"] = self.name
        env["CLAN_DESTINY_BACKUPS_ACTION"] = action.value
        env["CLAN_DESTINY_BACKUPS_LOCAL_PATH"] = str(local_path)
        env["CLAN_DESTINY_BACKUPS_TMP_DIR"] = str(self._tmp_dir)
        if run_status is not None:
            env["CLAN_DESTINY_BACKUPS_RUN_STATUS"] = run_status
        return env

    def _run_pre_hook(
        self,
        action: BackupAction,
        command: str,
    ) -> Path | None:
        assert self._tmp_dir is not None and self._result is not None
        pr = ProcessResult(self._tmp_dir, "pre-hook")
        self._result.pre_hook = pr
        with pr.tmp_capture_files():
            try:
                # A pre-hook gets the configured local_path; the resolved
                # path is not known yet (the pre-hook is what may produce it).
                pr.returncode = subprocess.call(
                    [command],
                    stdout=pr.stdout,
                    stderr=pr.stderr,
                    env=self._hook_env(action, Path(self._job.local_path)),
                )
            except FileNotFoundError:
                pr.returncode = 127
                return None
            except (PermissionError, OSError) as ex:
                pr.returncode = (
                    126
                    if isinstance(ex, PermissionError)
                    or getattr(ex, "errno", None) == errno.EACCES
                    else 127
                )
                return None
        # Read the (gzipped) captured stdout back to learn the new path.
        printed = _read_gzip_text(pr.stdout_fname).strip()
        return Path(printed) if printed else None

    def _run_post_hook(
        self,
        action: BackupAction,
        command: str,
        local_path: Path,
        ok: bool,
    ) -> None:
        assert self._tmp_dir is not None and self._result is not None
        pr = ProcessResult(self._tmp_dir, "post-hook")
        self._result.post_hook = pr
        with pr.tmp_capture_files():
            try:
                pr.returncode = subprocess.call(
                    [command],
                    stdout=pr.stdout,
                    stderr=pr.stderr,
                    env=self._hook_env(
                        action, local_path, "ok" if ok else "failed"
                    ),
                )
            except FileNotFoundError:
                pr.returncode = 127
            except (PermissionError, OSError) as ex:
                pr.returncode = (
                    126
                    if isinstance(ex, PermissionError)
                    or getattr(ex, "errno", None) == errno.EACCES
                    else 127
                )


class SshBackupJob(BackupJob):
    """Shared base for SSH-transport jobs (rsync, zfs), spec §1.2.

    Owns ONLY what rsync and zfs genuinely share: the cert client, the dial
    target, and the B§3.5 sender helper (the base buys *shared secure
    transport*, not *shared backup logic*, §0.4 decision 1). ControlMaster
    machinery lives in `SshChannel` and is used by `ZfsBackupJob` only —
    `RsyncBackupJob` lets rsync drive its own ssh (§1.2). Abstract: subclasses
    implement `_dump`/`_restore`/`subject`/`render_interactive_scripts`.
    """

    def __init__(
        self,
        name: str,
        type: config.BackupType,
        job: config.BackupJob,
        ssh_config: config.SSH,
    ) -> None:
        super().__init__(name, type, job)
        assert job.remote_host is not None and job.remote_path is not None
        self.remote_host = job.remote_host           # the authenticated identity
        # The SSH connection target (None => dial remote_host); the identity
        # stays remote_host. See spec-addendum-remote-endpoint.md.
        self.remote_endpoint = job.remote_endpoint   # dial target, or None
        self.remote_path = job.remote_path
        self.direction = job.direction
        self._ssh = ssh_config
        self.ssh_ca = ssh_ca.Client(ssh_config)      # JIT cert minting (B§4.3)
        self.private_key = ssh_config.private_key

    def dial_target(self) -> str:
        # Connect to the endpoint when set, else the identity; the identity
        # stays remote_host (spec-addendum-remote-endpoint.md; rsync.py:121).
        return self.remote_endpoint or self.remote_host

    def server_is_sender(self, action: BackupAction) -> bool:
        # The B§3.5 matrix, transport-independent (rsync.py:27-36). ZFS reuses
        # this exact function (§2.5): it is about which *end* sends data.
        return rsync.server_has_sender(action, self.direction)


class RsyncBackupJob(SshBackupJob):
    def __init__(
        self,
        name: str,
        job: config.BackupJob,
        ssh_config: config.SSH,
    ) -> None:
        super().__init__(name, config.BackupType.RSYNC, job, ssh_config)

    @override
    def _dump(self, local_path: Path) -> None:
        self._transfer(BackupAction.DUMP, local_path)

    @override
    def _restore(self, local_path: Path) -> None:
        self._transfer(BackupAction.RESTORE, local_path)

    def _transfer(self, action: BackupAction, local_path: Path) -> None:
        # §3.5 selects src/dst. The client mints a JIT cert (force-command
        # is fixed by the role, §3.1) and runs rsync with --rsync-path
        # carrying the base64 request marker (§3.6). Captures into
        # self._result.run.
        assert self._result is not None and self._tmp_dir is not None
        if action is BackupAction.DUMP and (
            self.direction is config.BackupDirection.PULL
        ):
            # On a pull-dump the client is the receiver; make sure the local
            # destination exists.
            os.makedirs(local_path, exist_ok=True)
        # Preserve rsync's trailing-slash semantics: a `/`-terminated
        # local_path means "transfer the contents of this directory". `Path`
        # strips the trailing slash, so re-append it when the configured
        # path had one and we are using that path (no pre-hook override).
        local_str = str(local_path)
        configured = self._job.local_path
        if configured.endswith("/") and local_str == configured.rstrip("/"):
            local_str += "/"
        commander = RsyncCommands(
            self.remote_host,
            local_str,
            self.remote_path,
            remote_endpoint=self.remote_endpoint,
        )
        cert_id = f"{socket.gethostname()}-{action.value}-{self.name}"
        with (
            self.ssh_ca.issue_cert(cert_id) as certificate,
            self._result.run.tmp_capture_files(),
        ):
            cmd = commander.mirror_copy(
                action,
                self.direction,
                self.private_key,
                certificate,
                job_name=self.name,
            )
            self._result.log.append(
                "INFO: rsync command: {}".format(" ".join(cmd))
            )
            try:
                subprocess.check_call(
                    cmd,
                    stdout=self._result.run.stdout,
                    stderr=self._result.run.stderr,
                )
            except subprocess.CalledProcessError as ex:
                self._result.log.append(f"ERROR: rsync failed:\n\n{ex}")
                self._result.run.returncode = ex.returncode
            else:
                self._result.run.returncode = 0

    @override
    def subject(self, status: str) -> str:
        return (
            f"{self.type.value} backup job #{self.name} {status} "
            f"({self.direction.value} by {socket.gethostname()})"
        )

    def _render_one_script(
        self,
        action: BackupAction,
        *,
        config_path: Path,
    ) -> str:
        commander = RsyncCommands(
            self.remote_host,
            str(self._job.local_path),
            self.remote_path,
            remote_endpoint=self.remote_endpoint,
        )
        # mirror_copy shlex.quotes every identity file, which would render a
        # literal '$CERT' the shell cannot expand. Pass a metachar-free
        # sentinel (shlex.quote leaves "__CERT__" bare), then swap it for the
        # double-quoted shell variable so the run-time cert path is used (and
        # spaces in the /run dir are tolerated). The real host-key path keeps
        # its proper quoting.
        argv = commander.mirror_copy(
            action,
            self.direction,
            self.private_key,
            Path("__CERT__"),
            job_name=self.name,
        )
        rsync_cmd = " ".join(argv).replace("__CERT__", '"$CERT"')
        job_name = shlex.quote(self.name)
        cfg = shlex.quote(str(config_path))
        local_path = shlex.quote(str(self._job.local_path))
        pre = self._hook_for(action, "pre")
        post = self._hook_for(action, "post")
        pre_q = "" if pre is None else shlex.quote(pre)
        post_q = "" if post is None else shlex.quote(post)
        return f"""#!/bin/sh
set -eu

d="$(mktemp -d -p /run clan-destiny-backups.XXXXXX)"
chmod 700 "$d"
trap 'rm -rf "$d"' EXIT

CERT="$(clan-destiny-backups -c {cfg} interactive-issue-cert {job_name} \\
    --out-dir "$d")"

export CLAN_DESTINY_BACKUPS_JOB={job_name}
export CLAN_DESTINY_BACKUPS_ACTION={action.value}
export CLAN_DESTINY_BACKUPS_LOCAL_PATH={local_path}
export CLAN_DESTINY_BACKUPS_TMP_DIR="$d"

# Hook overrides: empty = the configured hook, '-' = skip (spec §4.4).
PRE_HOOK="${{CLAN_DESTINY_BACKUPS_PRE_HOOK:-{pre_q}}}"
POST_HOOK="${{CLAN_DESTINY_BACKUPS_POST_HOOK:-{post_q}}}"

if [ -n "$PRE_HOOK" ] && [ "$PRE_HOOK" != "-" ]; then
    "$PRE_HOOK"
fi

set +e
{rsync_cmd}
rc=$?
set -e

if [ -n "$POST_HOOK" ] && [ "$POST_HOOK" != "-" ]; then
    if [ "$rc" -eq 0 ]; then
        CLAN_DESTINY_BACKUPS_RUN_STATUS=ok "$POST_HOOK"
    else
        CLAN_DESTINY_BACKUPS_RUN_STATUS=failed "$POST_HOOK"
    fi
fi

exit "$rc"
"""

    @override
    def render_interactive_scripts(
        self,
        dest: Path,
        *,
        config_path: Path,
    ) -> None:
        for action, name in (
            (BackupAction.DUMP, "dump.sh"),
            (BackupAction.RESTORE, "restore.sh"),
        ):
            script = self._render_one_script(
                action, config_path=config_path
            )
            path = dest / name
            path.write_text(script)
            path.chmod(0o750)


class ResticB2BackupJob(BackupJob):
    TAGS: frozenset[str] = frozenset(
        {
            "systemd_unit=clan-destiny-backups.service",
        }
    )

    def __init__(
        self,
        name: str,
        job: config.BackupJob,
        restic_details: config.Restic,
    ) -> None:
        super().__init__(name, config.BackupType.RESTIC_B2, job)
        assert job.password_path is not None and job.retention is not None
        bucket = restic_details.b2.bucket
        self.repository: str = f"b2:{bucket}:{name}"
        self.local_path: str = job.local_path
        self.password_path: Path = job.password_path
        self.one_file_system: bool = job.one_file_system
        self.retention: str = job.retention
        self.b2_key_id: str = restic_details.b2.key_id
        self.b2_application_key: str = restic_details.b2.application_key
        self.cache_dir: Path = restic_details.cache_dir

    def _write_dump_script(self, dest_dir: Path, local_path: Path) -> Path:
        quoted_path = shlex.quote(str(local_path))
        cache_dir = shlex.quote(str(self.cache_dir))
        tag_options = " ".join(f"--tag {tag}" for tag in self.TAGS)
        if self.one_file_system is True:
            one_file_system_option = "--one-file-system"
        else:
            one_file_system_option = ""
        script_path = dest_dir / "dump.sh"
        with script_path.open("wb") as fp:
            os.fchmod(fp.fileno(), 0o750)
            written = fp.write(
                f"""#!/bin/sh
export B2_ACCOUNT_ID={self.b2_key_id}
export B2_ACCOUNT_KEY={self.b2_application_key}
set -x
restic() {{
    command restic                              \\
        --repo {self.repository}                \\
        --password-file {self.password_path}    \\
        --cache-dir {cache_dir}                 \\
        "$@"
}}
restic snapshots 2>&- || {{
    restic --quiet init || exit 1;
}}
restic --quiet backup {tag_options} {one_file_system_option} {quoted_path}
restic --quiet forget {tag_options} --prune --keep-within {self.retention}
restic --quiet check
""".encode()
            )
            assert written > 0
        return script_path

    def _write_restore_script(self, dest_dir: Path, dest_path: Path) -> Path:
        quoted_dest = shlex.quote(str(dest_path))
        cache_dir = shlex.quote(str(self.cache_dir))
        script_path = dest_dir / "restore.sh"
        with script_path.open("wb") as fp:
            os.fchmod(fp.fileno(), 0o750)
            written = fp.write(
                f"""#!/bin/sh
export B2_ACCOUNT_ID={self.b2_key_id}
export B2_ACCOUNT_KEY={self.b2_application_key}
set -x
exec restic                                 \\
    --repo {self.repository}                \\
    --password-file {self.password_path}    \\
    --cache-dir {cache_dir}                 \\
    restore --target {quoted_dest} latest
""".encode()
            )
            assert written > 0
        return script_path

    def _run_script(self, script_path: Path) -> None:
        assert self._result is not None
        with self._result.run.tmp_capture_files():
            self._result.log.append(
                f"INFO: Executing {script_path}, see details in attached files."
            )
            try:
                subprocess.check_call(
                    [str(script_path)],
                    stdout=self._result.run.stdout,
                    stderr=self._result.run.stderr,
                )
            except subprocess.CalledProcessError as ex:
                self._result.log.append(
                    f'ERROR: "{script_path}" failed:\n\n{ex}'
                )
                self._result.run.returncode = ex.returncode
            else:
                self._result.run.returncode = 0

    @override
    def _dump(self, local_path: Path) -> None:
        assert self._tmp_dir is not None
        self._run_script(self._write_dump_script(self._tmp_dir, local_path))

    @override
    def _restore(self, local_path: Path) -> None:
        # restic snapshots embed the full realpath, so the natural restore
        # target is the job's local_path (== local_path here).
        assert self._tmp_dir is not None
        self._run_script(self._write_restore_script(self._tmp_dir, local_path))

    @override
    def subject(self, status: str) -> str:
        return (
            f"{self.type.value} backup job #{self.name} {status} "
            f"(push by {socket.gethostname()})"
        )

    @override
    def render_interactive_scripts(
        self,
        dest: Path,
        *,
        config_path: Path,
    ) -> None:
        """Render self-contained restic dump/restore scripts into `dest`,
        used by `interactive` (§4.4). restic scripts need no cert or config
        path, so that argument is unused here."""
        local = Path(self._job.local_path)
        self._write_dump_script(dest, local)
        self._write_restore_script(dest, local)
