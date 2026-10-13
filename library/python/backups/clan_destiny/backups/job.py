# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""BackupJob: the program spine (spec AR-1§2.3-AR-1§2.6).

A `BackupJob` is a single-use RAII context manager with one generic action
runner (`_run`) shared by `dump()` and `restore()`. Subclasses implement the
transfer via `_dump`/`_restore`. The load-bearing logic (RAII, hook ordering,
pre-hook stdout path resolution + containment, exit-code translation) lives
here; per-type transfer knowledge lives in the subclasses.
"""

import datetime
import enum
import gzip
import logging
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

from pathlib import Path
from typing import Self, assert_never, override

from clan_destiny.backups import config, rsync, ssh_ca, zfs
from clan_destiny.backups.abort import Aborter
from clan_destiny.backups.channel import SshChannel
from clan_destiny.backups.result import BackupResult, ProcessResult
from clan_destiny.backups.rsync import RsyncCommands

logger = logging.getLogger("backups.job")


# BackupAction lives in config.py (next to BackupType/BackupDirection) so
# rsync.py and job.py can both import it without a job<->rsync import cycle
# (spec AR-1§2.3); re-exported here for convenience.
BackupAction = config.BackupAction


class HookPhase(enum.Enum):
    """Which side of a transfer a hook runs on (spec AR-1§2.5)."""

    PRE = "pre"
    POST = "post"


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
        *,
        aborter: Aborter | None = None,
    ) -> None:
        self.name = name
        self.type = type
        self._job = job
        self._tmp_dir: Path | None = None
        self._result: BackupResult | None = None
        self._invalidated = False
        # The wall-clock Aborter the orchestrator threads in (AR-2§2.9); transfer
        # subprocesses register with it so a timeout can kill them. A job built
        # outside the orchestrator — tests, the interactive path — gets a fresh
        # no-op Aborter (never fired) and so spawns like plain subprocess.
        self._aborter = aborter if aborter is not None else Aborter()

    # ---- construction ---------------------------------------------------

    # quoted fwd ref: enclosing class unbound mid-body; needs py3.14/PEP 649.
    @classmethod
    def from_name_and_config(
        cls,
        name: str,
        cfg: config.Config,
        aborter: Aborter | None = None,
    ) -> "BackupJob":
        """Build the job `name` from `cfg`, which must be a job of this host."""
        try:
            job = cfg.jobs_by_name[name]
        except KeyError:
            known = ", ".join(sorted(cfg.jobs_by_name)) or "(none)"
            msg = f"unknown job {name}; this config lists: {known}"
            raise ValueError(msg) from None
        # The config lists every job of the fleet, so a name alone does not
        # make a job runnable here. Reject before the type dispatch below,
        # whose asserts rely on the Config-level guarantees that hold for a
        # LOCAL job only: a local restic-b2 job has a password path and a
        # restic block, and a local rsync/zfs job has an ssh block
        # (Config.validate_config_requirements).
        if job.local_host != cfg.fqdn:
            raise ValueError(
                f"job {name} runs on {job.local_host}, not on this host "
                f"({cfg.fqdn}); its backup directory and its hook programs "
                f"only exist there, so run the command on {job.local_host}"
            )
        if job.type == config.BackupType.RSYNC:
            assert job.remote_host is not None
            assert job.remote_path is not None
            assert cfg.ssh is not None
            return RsyncBackupJob(name, job, cfg.ssh, aborter=aborter)
        if job.type == config.BackupType.ZFS:
            assert cfg.ssh is not None
            # ZfsBackupJob needs the global fqdn (for the AR-2§2.2 sync-snap name)
            # and the global sync-snap prefix (AR-2§4.6), neither of which lives on
            # the per-job config — thread them from the Config here.
            return ZfsBackupJob(
                name,
                job,
                cfg.ssh,
                fqdn=cfg.fqdn,
                sync_snap_prefix=cfg.zfs.sync_snap_prefix,
                aborter=aborter,
            )
        if job.type == config.BackupType.RESTIC_B2:
            assert cfg.restic is not None
            return ResticB2BackupJob(name, job, cfg.restic, aborter=aborter)
        raise ValueError(f"{name} has unknown job type {job.type.value}")

    # ---- RAII (spec AR-1§2.4.1) ---------------------------------------------

    def __enter__(self) -> Self:
        if self._invalidated:
            raise RuntimeError("BackupJob already used")
        # The job dir holds only capture files and rendered scripts (secret
        # material lives under /run, AR-1§4.3). resolve(strict=True) keeps the
        # later is_relative_to containment checks sound (AR-1§2.5.1).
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

    # ---- generic runner (spec AR-1§2.4.2, AR-1§2.5) -----------------------------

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

    def _hook_for(self, action: BackupAction, when: HookPhase) -> str | None:
        # The configured AbsolutePath/None for this phase+action (no getattr).
        # mypy narrows each enum through the `is` checks, so the assert_never
        # arms make a new HookPhase/BackupAction member a compile-time error here
        # until it is handled (spec AR-1§2.5).
        job = self._job
        if when is HookPhase.PRE:
            if action is BackupAction.DUMP:
                return job.pre_dump_command
            if action is BackupAction.RESTORE:
                return job.pre_restore_command
            assert_never(action)
        if when is HookPhase.POST:
            if action is BackupAction.DUMP:
                return job.post_dump_command
            if action is BackupAction.RESTORE:
                return job.post_restore_command
            assert_never(action)
        assert_never(when)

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

        pre = self._hook_for(action, HookPhase.PRE)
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

        post = self._hook_for(action, HookPhase.POST)
        if post is not None:
            ok = result.run.returncode == 0
            # local_path is the resolved transfer path (configured, or the
            # pre-hook's override per AR-1§2.5.1) so a cleanup post-hook sees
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
                # Via the Aborter so a hung hook is bounded by the wall-clock
                # timeout (AR-2§2.9). PermissionError (a non-executable hook, EACCES)
                # -> 126; any other OSError, incl. FileNotFoundError, -> 127.
                pr.returncode = self._aborter.run(
                    [command],
                    stdout=pr.stdout,
                    stderr=pr.stderr,
                    env=self._hook_env(action, Path(self._job.local_path)),
                )
            except PermissionError:  # must be first as it inherits from OSError
                pr.returncode = 126
                return None
            except OSError:
                pr.returncode = 127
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
                pr.returncode = self._aborter.run(
                    [command],
                    stdout=pr.stdout,
                    stderr=pr.stderr,
                    env=self._hook_env(
                        action, local_path, "ok" if ok else "failed"
                    ),
                )
            except PermissionError:  # must be first as it inherits from OSError
                pr.returncode = 126
            except OSError:
                pr.returncode = 127


class SshBackupJob(BackupJob):
    """Shared base for SSH-transport jobs (rsync, zfs), spec AR-2§1.2.

    Owns ONLY what rsync and zfs genuinely share: the cert client, the dial
    target, and the AR-1§3.5 sender helper (the base buys *shared secure
    transport*, not *shared backup logic*, AR-2§0.4 decision 1). ControlMaster
    machinery lives in `SshChannel` and is used by `ZfsBackupJob` only —
    `RsyncBackupJob` lets rsync drive its own ssh (AR-2§1.2). Abstract: subclasses
    implement `_dump`/`_restore`/`subject`/`render_interactive_scripts`.
    """

    def __init__(
        self,
        name: str,
        type: config.BackupType,
        job: config.BackupJob,
        ssh_config: config.SSH,
        *,
        aborter: Aborter | None = None,
    ) -> None:
        super().__init__(name, type, job, aborter=aborter)
        assert job.remote_host is not None and job.remote_path is not None
        self.remote_host = job.remote_host           # the authenticated identity
        # The SSH connection target (None => dial remote_host); the identity
        # stays remote_host. See spec-addendum-remote-endpoint.md.
        self.remote_endpoint = job.remote_endpoint   # dial target, or None
        self.remote_path = job.remote_path
        self.direction = job.direction
        self._ssh = ssh_config
        self.ssh_ca = ssh_ca.Client(ssh_config)      # JIT cert minting (AR-1§4.3)
        self.private_key = ssh_config.private_key

    def dial_target(self) -> str:
        # Connect to the endpoint when set, else the identity; the identity
        # stays remote_host (spec-addendum-remote-endpoint.md; rsync.py:121).
        return self.remote_endpoint or self.remote_host

    def server_is_sender(self, action: BackupAction) -> bool:
        # The AR-1§3.5 matrix, transport-independent (rsync.py:27-36). ZFS reuses
        # this exact function (AR-2§2.5): it is about which *end* sends data.
        return rsync.server_has_sender(action, self.direction)


# The cert is passed to mirror_copy as Path("__CERT__"): a placeholder we find
# in the otherwise-finished rsync token and replace with a run-time expansion
# of $CERT (the cert path is minted just before the transfer, AR-1§4.5).
_CERT_SENTINEL = "__CERT__"
# A double-quoted expansion is a complete, self-contained shell-word fragment;
# concatenated to the shlex.quote'd literal halves around it (no whitespace
# between), the shell folds them into one word. Double-quoted so a /run path
# with spaces survives the shell (rsync then word-splits the --rsh value).
_CERT_SHELL_EXPANSION = '"$CERT"'


def _quote_rsync_command(argv: tuple[str, ...]) -> str:
    """Shell-quote a rsync argv (from RsyncCommands) into one `/bin/sh` line.

    Every token is `shlex.quote`d so it survives re-tokenisation by the shell
    that runs the rendered interactive script — byte-for-byte the argv rsync is
    handed when the tuple is exec'd directly (`_transfer`). This matters most
    for the `--rsh=ssh -F none -o ... -i KEY -i CERT` token: its embedded
    spaces would otherwise be split by the shell, handing every ssh option
    (`-F`, `-o BatchMode=yes`, `-i ...`) to rsync instead of ssh. rsync expects
    the whole transport command as one argument and word-splits it itself.

    The cert path is minted at run time, so the token carrying `__CERT__` is
    quoted in two literal halves around a `"$CERT"` expansion, then
    concatenated: adjacent shell-quoting contexts with no whitespace between
    them form a single word. This rests only on shlex.quote's *documented*
    contract — it returns one safe shell token for its input — and on POSIX
    word concatenation, NOT on which quote character shlex.quote happens to use
    (single-quoting is an undocumented detail). So `$CERT` is the only thing the
    shell expands, whatever else lives in the token (e.g. a `$` in the key path).
    """
    parts: list[str] = []
    for tok in argv:
        if _CERT_SENTINEL in tok:
            before, _, after = tok.partition(_CERT_SENTINEL)
            quoted = shlex.quote(before) + _CERT_SHELL_EXPANSION
            if after:
                quoted += shlex.quote(after)
            parts.append(quoted)
        else:
            parts.append(shlex.quote(tok))
    return " ".join(parts)


class RsyncBackupJob(SshBackupJob):
    def __init__(
        self,
        name: str,
        job: config.BackupJob,
        ssh_config: config.SSH,
        *,
        aborter: Aborter | None = None,
    ) -> None:
        super().__init__(
            name, config.BackupType.RSYNC, job, ssh_config, aborter=aborter
        )

    @override
    def _dump(self, local_path: Path) -> None:
        self._transfer(BackupAction.DUMP, local_path)

    @override
    def _restore(self, local_path: Path) -> None:
        self._transfer(BackupAction.RESTORE, local_path)

    def _transfer(self, action: BackupAction, local_path: Path) -> None:
        # AR-1§3.5 selects src/dst. The client mints a JIT cert (force-command
        # is fixed by the role, AR-1§3.1) and runs rsync with --rsync-path
        # carrying the base64 request marker (AR-1§3.6). Captures into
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
            # Via the Aborter (process-group leader) so the wall-clock timeout
            # can collapse rsync AND the ssh child it forks (AR-2§2.9); a timeout
            # raises JobTimeout out of here, never a nonzero return.
            rc = self._aborter.run(
                cmd,
                stdout=self._result.run.stdout,
                stderr=self._result.run.stderr,
            )
            if rc != 0:
                self._result.log.append(
                    f"ERROR: rsync failed with exit code {rc}"
                )
            self._result.run.returncode = rc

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
        # mirror_copy emits the ssh transport as one `--rsh=ssh -F none -o ...
        # -i KEY -i CERT` token (the value rsync word-splits itself). The cert
        # path is minted at run time, so pass a metachar-free sentinel
        # (shlex.quote leaves "__CERT__" bare) that _quote_rsync_command swaps
        # for a live `$CERT` reference while quoting the token whole so the
        # shell does not split the ssh options into rsync arguments.
        argv = commander.mirror_copy(
            action,
            self.direction,
            self.private_key,
            Path("__CERT__"),
            job_name=self.name,
        )
        rsync_cmd = _quote_rsync_command(argv)
        job_name = shlex.quote(self.name)
        cfg = shlex.quote(str(config_path))
        local_path = shlex.quote(str(self._job.local_path))
        pre = self._hook_for(action, HookPhase.PRE)
        post = self._hook_for(action, HookPhase.POST)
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

# Hook overrides: empty = the configured hook, '-' = skip (spec AR-1§4.4).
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


def _newest_snapshot(
    snapshots: tuple[zfs.Snapshot, ...],
) -> zfs.Snapshot | None:
    # The createtxg-newest snapshot (receiver-assigned, unspoofable order, AR-2§2.1).
    return max(snapshots, key=lambda s: s.createtxg) if snapshots else None


def _wait_pipeline(
    aborter: Aborter,
    sender: subprocess.Popen[bytes],
    receiver: subprocess.Popen[bytes],
) -> tuple[int, int]:
    """Wait for both ends of a AR-2§2.4 transfer pipeline through the Aborter so a
    wall-clock timeout that kills the ends re-raises JobTimeout here (AR-2§2.9); on
    ANY exception kill BOTH so a stuck `zfs send`/`receive` is not left running
    before the unwind (the wall-clock abort already SIGKILLs the registered
    groups; systemd KillMode=control-group is the unit-level backstop). Returns
    (send_rc, recv_rc)."""
    try:
        recv_rc = aborter.wait(receiver)
        send_rc = aborter.wait(sender)
    except BaseException:
        for proc in (sender, receiver):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        raise
    return send_rc, recv_rc


class ZfsBackupJob(SshBackupJob):
    """ZFS replication over the locked-down SSH transport (spec AR-2§2).

    Drives the AR-2§2.3-AR-2§2.7 algorithm (snapshot inventory, GUID matching,
    full/incremental/resume, the client pipeline, in-band GFS retention) over a
    single SshChannel (AR-2§1.4) and one minted cert (AR-2§1.5). restore-pull is refused
    client-side (AR-2§2.5.3). The orchestrator's per-job isolation, wall-clock
    timeout and per-dataset flock live OUTSIDE this class (AR-2§2.9).
    """

    def __init__(
        self,
        name: str,
        job: config.BackupJob,
        ssh_config: config.SSH,
        *,
        fqdn: str,
        sync_snap_prefix: str,
        aborter: Aborter | None = None,
    ) -> None:
        super().__init__(
            name, config.BackupType.ZFS, job, ssh_config, aborter=aborter
        )
        self.raw = job.zfs_raw_send
        # The authoritative local fqdn (AR-1§1.2) and the fleet-wide sync-snap
        # prefix (AR-2§4.6): both come from the Config, not the per-job block, so
        # from_name_and_config threads them in (AR-2§2.2 names sync snapshots
        # `<prefix><fqdn>:<ts>`; AR-2§2.5.1 prunes by the prefix).
        self._fqdn = fqdn
        self._sync_snap_prefix = sync_snap_prefix

    # ---- BackupJob extension points -------------------------------------

    @override
    def _dump(self, local_path: Path) -> None:
        self._replicate(BackupAction.DUMP, local_path)

    @override
    def _restore(self, local_path: Path) -> None:
        self._replicate(BackupAction.RESTORE, local_path)

    @override
    def subject(self, status: str) -> str:
        return (
            f"{self.type.value} backup job #{self.name} {status} "
            f"({self.direction.value} by {self._fqdn})"
        )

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
            script = self._render_one_script(action, config_path=config_path)
            path = dest / name
            path.write_text(script)
            path.chmod(0o750)

    def _render_one_script(
        self,
        action: BackupAction,
        *,
        config_path: Path,
    ) -> str:
        # zfs replication chooses its strategy (full/incremental/resume) from
        # the live snapshot inventory at run time, so — unlike the rsync script
        # — there is no static pipeline to edit; the script delegates to the
        # production path for the single job (developer convenience, AR-2§2.8; not
        # on the security-critical path, which is `_replicate`).
        cfg = shlex.quote(str(config_path))
        job_name = shlex.quote(self.name)
        verb = "dump" if action is BackupAction.DUMP else "restore"
        return f"""#!/bin/sh
set -eu
exec clan-destiny-backups -c {cfg} {verb} --job {job_name}
"""

    # ---- the algorithm (AR-2§2.3-AR-2§2.7) --------------------------------------

    def local_dataset_ready(self, action: BackupAction) -> bool:
        """Type-aware readiness for the orchestrator preflight (AR-2§2.8).

        The local-dataset analogue of rsync's path health check. When the
        client is the data SENDER (dump-push), the live source dataset must
        already exist; when the client is the RECEIVER (dump-pull bootstrap,
        restore-push after a loss), the leaf is created by the local
        `zfs receive`, so only its PARENT need exist — mirroring the agent's
        op-aware readiness (AR-2§3.3) so a first-ever backup/restore can bootstrap.
        """
        dataset = self._job.local_path
        if self.server_is_sender(action):
            return zfs.parent_exists(dataset)
        return zfs.dataset_exists(dataset)

    def _replicate(self, action: BackupAction, local_path: Path) -> None:
        """Drive AR-2§2.3-AR-2§2.7 over one SshChannel and one minted cert.

        `local_path` is the local DATASET name. A pre-hook stdout path override
        is rejected for zfs (AR-2§2.8): a hook cannot redirect a dataset send.
        """
        assert self._result is not None

        # restore-pull is unsupported (AR-2§2.5.3). Refuse client-side; the agent
        # ALSO rejects a recv on a restore (defense in depth). Pull jobs back up
        # but cannot be restored through this tool.
        if (
            action == BackupAction.RESTORE
            and self.direction == config.BackupDirection.PULL
        ):
            self._log_failure(
                "restore is not supported for zfs pull jobs "
                "(restore-pull is unsupported)"
            )
            return

        configured = self._job.local_path
        if str(local_path) != configured:
            self._log_failure(
                "pre-hook path override is not supported for zfs jobs"
            )
            return

        # One cert for the whole job; it need only be valid at CONNECTION time
        # (AR-2§1.5). zfs send -c already compresses, so disable SSH compression
        # (AR-2§1.4.3); SshChannel itself stays backend-agnostic.
        with (
            self.ssh_ca.issue_cert(
                f"{self._fqdn}-{action.value}-{self.name}"
            ) as cert,
            SshChannel(
                dial_target=self.dial_target(),
                identity_files=[self.private_key, cert],
                ssh_options=["-o", "Compression=no"],
                aborter=self._aborter,
            ) as chan,
            self._result.run.tmp_capture_files(),
        ):
            server_sends = self.server_is_sender(action)

            # dump-push creates a fresh sync snapshot locally (AR-2§2.5.1 step 1) so
            # the send fixes a consistent point; it becomes the newest local
            # snapshot and thus the transfer target. The other served cells
            # replicate an existing snapshot (AR-2§2.5.2/AR-2§2.5.3).
            sync_short: str | None = None
            if action is BackupAction.DUMP and not server_sends:
                sync_short = self._create_sync_snapshot()
                if sync_short is None:
                    return  # failure already logged

            # Inventory both ends (snapshots + dataset-level resume token,
            # AR-2§2.1/AR-2§2.6). The end the client does not own is reached via the
            # `list` op (AR-2§3.3); an absent remote dataset (first run) parses to an
            # empty inventory (the bootstrap signal, AR-2§2.3).
            local_inv = zfs.DatasetInventory.from_zfs_list(
                self._zfs_list_local(), pinned_dataset=configured
            )
            remote_inv = zfs.DatasetInventory.from_zfs_list(
                self._run_list(chan, action), pinned_dataset=self.remote_path
            )

            ok = self._run_transfer(
                chan, action, server_sends, local_inv, remote_inv,
                target_short=sync_short,
            )

            # In-band retention — ONLY after a SUCCESSFUL dump (AR-2§2.7); a failed
            # dump never prunes, so history is preserved while backups are
            # broken. Restore never prunes.
            if ok and action is BackupAction.DUMP:
                if not server_sends and sync_short is not None:
                    # dump-push: prune old local source sync snapshots (AR-2§2.5.1
                    # step 5), keeping the just-sent one (the next incr base).
                    self._prune_local_source_sync_snaps(sync_short)
                self._apply_retention(chan, server_sends)

    # ---- per-cell mechanics ---------------------------------------------

    def _run_transfer(
        self,
        chan: SshChannel,
        action: BackupAction,
        server_sends: bool,
        local_inv: zfs.DatasetInventory,
        remote_inv: zfs.DatasetInventory,
        *,
        target_short: str | None = None,
    ) -> bool:
        """Choose the strategy (AR-2§2.3) and move the data (AR-2§2.4). Emits one
        `strategy=...` line per transfer to the run log AND stderr before the
        data moves (AR-2§2.3). On a resume that does NOT reach the target, a second
        (incremental) transfer follows with its own line — so a resume→catch-up
        run legitimately logs two lines, one per transfer. `target_short` pins
        the dump-push target to the sync snapshot we created (else a foreign
        snapshotter racing a higher createtxg in could be sent instead). Returns
        True on success."""
        assert self._result is not None
        run = self._result.run

        # Source = the end holding the data to send; dest = the receiver.
        if server_sends:  # dump-pull, restore-push: the server is the source
            source_inv, dest_inv = remote_inv, local_inv
        else:  # dump-push: the local client is the source
            source_inv, dest_inv = local_inv, remote_inv

        # 1. Resume first if the receiver left an interrupted-receive token
        #    (AR-2§2.3 step 1, AR-2§2.6), then re-evaluate against refreshed inventories.
        if dest_inv.resume_token is not None:
            self._log_strategy("resume")
            rc = self._send_resume(
                chan, action, server_sends, dest_inv.resume_token
            )
            run.returncode = rc
            if rc != 0:
                return False
            local_inv = zfs.DatasetInventory.from_zfs_list(
                self._zfs_list_local(), pinned_dataset=self._job.local_path
            )
            remote_inv = zfs.DatasetInventory.from_zfs_list(
                self._run_list(chan, action), pinned_dataset=self.remote_path
            )
            source_inv, dest_inv = (
                (remote_inv, local_inv)
                if server_sends
                else (local_inv, remote_inv)
            )

        # 2. The target snapshot of the source. For dump-push it is EXACTLY the
        #    sync snapshot we created (AR-2§2.5.1) — never the createtxg-newest, which
        #    a foreign snapshotter (sanoid) could win by creating a higher-txg
        #    snapshot between our `zfs snapshot` and our `zfs list`. For
        #    dump-pull/restore-push it is the server's latest existing snapshot.
        if target_short is not None:
            target = next(
                (s for s in source_inv.snapshots if s.short == target_short),
                None,
            )
        else:
            target = _newest_snapshot(source_inv.snapshots)
        if target is None:
            self._log_failure(
                "no snapshot available to replicate (the source has none); a "
                "pull dump needs the server to be snapshotting its own data"
            )
            return False

        # Already on the destination (e.g. the resume reached it) => done.
        if any(s.guid == target.guid for s in dest_inv.snapshots):
            run.returncode = 0
            return True

        # 3. Strategy: incremental from the most-recent-common (AR-2§2.3 step 2),
        #    else a full send into an empty destination (step 3), else REFUSE —
        #    never destroy — on divergent histories (step 4).
        common = source_inv.most_recent_common(dest_inv)
        if common is not None:
            self._log_strategy("incremental")
        elif not dest_inv.snapshots:
            self._log_strategy("full")
        else:
            self._log_failure(
                "cowardly refusing: the source and destination have diverged "
                "(no common snapshot); reconcile by hand"
            )
            return False

        # 4. Move the data (AR-2§2.4). For a dump-pull local receive, stamp the
        #    just-received snapshot with the CLIENT's clock (symmetric to the
        #    server's stamp on dump-push, AR-2§2.5.2/AR-2§2.7); t0 is captured at
        #    receive-start.
        t0 = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        base_short = common.short if common is not None else None
        rc = self._send_snapshot(
            chan, action, server_sends, target.short, base_short
        )
        run.returncode = rc
        if rc != 0:
            return False
        if server_sends and action is BackupAction.DUMP:
            self._stamp_local_received(target.short, t0)
        return True

    # ---- inventory + op plumbing ----------------------------------------

    def _zfs_list_local(self) -> str:
        # Local inventory of the job's local dataset. An absent dataset (a
        # dump-pull first run) exits non-zero with empty stdout, which parses to
        # an empty inventory (the bootstrap signal, AR-2§2.3).
        proc = subprocess.run(
            zfs.list_argv(self._job.local_path),
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout

    def _run_list(self, chan: SshChannel, action: BackupAction) -> str:
        # The `list` op. The agent returns exit 0 + EMPTY stdout when the leaf is
        # absent (the positive bootstrap signal, AR-2§3.3), so this returns "" for an
        # absent dataset; it RAISES on any non-zero exit (surfacing stderr) so a
        # transient failure is never silently read as an empty inventory.
        marker = zfs.ZfsListRequest(
            job_name=self.name, action=action.value
        ).encode()
        proc = chan.popen(
            marker,
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, err = self._aborter.communicate(proc)
        if proc.returncode != 0:
            raise RuntimeError(
                f"`list` op for {self.remote_path} failed: "
                f"{err.decode(errors='replace').strip()}"
            )
        return out.decode()

    def _create_sync_snapshot(self) -> str | None:
        # The AR-2§2.2 sync snapshot, named `<prefix><fqdn>:<YYYYMMDDThhmmssZ>` with
        # the timestamp generated in UTC (never naive local time). Returns the
        # short name, or None on failure (logged).
        assert self._result is not None
        ts = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y%m%dT%H%M%SZ"
        )
        short = f"{self._sync_snap_prefix}{self._fqdn}:{ts}"
        rc = subprocess.call(
            ["zfs", "snapshot", f"{self._job.local_path}@{short}"],
            stdout=subprocess.DEVNULL,
            stderr=self._result.run.stderr,
        )
        if rc != 0:
            self._log_failure(
                f"could not create the sync snapshot "
                f"{self._job.local_path}@{short}"
            )
            return None
        return short

    def _send_snapshot(
        self,
        chan: SshChannel,
        action: BackupAction,
        server_sends: bool,
        target_short: str,
        base_short: str | None,
    ) -> int:
        # The AR-2§2.4 transfer of one snapshot. `zfs send` always carries -c -L
        # (-L keeps recordsize>128K blocks intact so -c is not decompressed away,
        # openzfs dmu_send.c:1603-1611; a no-op below 128K), plus -w iff raw and
        # -i @<base> iff incremental.
        if server_sends:  # server runs `zfs send`, the client receives locally
            marker = zfs.ZfsSendRequest(
                job_name=self.name,
                action=action.value,
                target=target_short,
                base=base_short,
                raw=self.raw,
            ).encode()
            return self._pipe_op_send_to_local(
                chan, marker, is_backup_receive=action is BackupAction.DUMP
            )
        # client (local) runs `zfs send`, the server receives via the recv op
        send_argv = ["zfs", "send", "-c", "-L"]
        if self.raw:
            send_argv.append("-w")
        if base_short is not None:
            send_argv += ["-i", f"@{base_short}"]
        send_argv.append(f"{self._job.local_path}@{target_short}")
        recv_marker = zfs.ZfsRecvRequest(
            job_name=self.name, action="dump"
        ).encode()
        return self._pipe_local_send_to_op(chan, send_argv, recv_marker)

    def _send_resume(
        self,
        chan: SshChannel,
        action: BackupAction,
        server_sends: bool,
        token: str,
    ) -> int:
        # The resume send carries ONLY the token (AR-2§2.6). When the server sends,
        # the agent re-pins the token server-side (AR-2§3.6) before streaming; when
        # the client sends (dump-push), the `zfs send -t` runs locally against
        # the client's own source — no agent re-pin needed.
        if server_sends:
            marker = zfs.ZfsSendRequest(
                job_name=self.name, action=action.value, resume_token=token
            ).encode()
            return self._pipe_op_send_to_local(
                chan, marker, is_backup_receive=action is BackupAction.DUMP
            )
        send_argv = ["zfs", "send", "-t", token]
        recv_marker = zfs.ZfsRecvRequest(
            job_name=self.name, action="dump"
        ).encode()
        return self._pipe_local_send_to_op(chan, send_argv, recv_marker)

    def _pipe_local_send_to_op(
        self,
        chan: SshChannel,
        send_argv: list[str],
        recv_marker: str,
    ) -> int:
        # dump-push: local `zfs send` -> the server `recv` op (append-only).
        assert self._result is not None
        run = self._result.run
        sender = self._aborter.spawn(
            send_argv, stdout=subprocess.PIPE, stderr=run.stderr
        )
        assert sender.stdout is not None
        try:
            receiver = chan.popen(
                recv_marker,
                stdin=sender.stdout,
                stdout=subprocess.DEVNULL,
                stderr=run.stderr,
            )
        finally:
            # Close our copy of the read end so the receiver sees EOF when the
            # sender finishes (only the receiver's dup then remains).
            sender.stdout.close()
        send_rc, recv_rc = _wait_pipeline(self._aborter, sender, receiver)
        return send_rc or recv_rc

    def _pipe_op_send_to_local(
        self,
        chan: SshChannel,
        send_marker: str,
        *,
        is_backup_receive: bool,
    ) -> int:
        # dump-pull / restore-push: the server `send` op -> a local `zfs
        # receive`. A dump-pull receive writes a BACKUP dataset, hardened
        # append-only + read-only; a restore-push receive writes the client's
        # own LIVE dataset, so it overwrites divergence with -F (AR-2§2.4).
        assert self._result is not None
        run = self._result.run
        if is_backup_receive:
            recv_argv = [
                "zfs", "receive", "-s", "-u",
                "-o", "readonly=on", "-o", "canmount=noauto",
                # Strip the trusted-time namespace from the stream (safety #1):
                # a compromised server could `zfs send -p` a forged received_at
                # on the source snapshot/dataset; `-x` keeps RECEIVED_AT_PROP
                # authoritative-by-construction so only our local stamp writes it.
                # NOT on the restore-push live-dataset receive below (not a backup,
                # not retention-bucketed).
                "-x", zfs.RECEIVED_AT_PROP,
                self._job.local_path,
            ]
        else:
            recv_argv = ["zfs", "receive", "-s", "-F", self._job.local_path]
        sender = chan.popen(
            send_marker,
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=run.stderr,
        )
        assert sender.stdout is not None
        try:
            receiver = self._aborter.spawn(
                recv_argv,
                stdin=sender.stdout,
                stdout=run.stdout,
                stderr=run.stderr,
            )
        finally:
            sender.stdout.close()
        send_rc, recv_rc = _wait_pipeline(self._aborter, sender, receiver)
        return send_rc or recv_rc

    def _log_strategy(self, strategy: str) -> None:
        # Exactly one fixed, grep-able token per transfer (AR-2§2.3), to BOTH the run
        # log and stderr (the VM resume test greps stderr for `strategy=resume`).
        assert self._result is not None
        line = f"strategy={strategy}"
        self._result.log.append(line)
        print(f"clan-destiny-backups: {line}", file=sys.stderr)

    def _stamp_local_received(self, short: str, t0: int) -> None:
        # dump-pull stamps the just-received snapshot with the CLIENT's clock at
        # receive-start (AR-2§2.5.2/AR-2§2.7); a failed stamp is a warning, not a failure
        # (an unstamped snapshot is kept by select_for_retention).
        assert self._result is not None
        rc = subprocess.call(
            zfs.received_at_set_argv(self._job.local_path, short, t0),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if rc != 0:
            self._result.log.append(
                f"WARNING: could not stamp received_at on {short!r} "
                f"(backup OK; retention will keep it)"
            )

    # ---- retention (AR-2§2.7) -----------------------------------------------

    def _prune_local_source_sync_snaps(self, keep_short: str) -> None:
        # dump-push step 5 (AR-2§2.5.1): destroy old `<sync_snap_prefix>*` snapshots
        # on the local SOURCE except the just-sent one (the next incremental
        # base). Local-only, prefix-scoped; never touches foreign snapshots. A
        # prune failure is a warning, never a job failure (AR-2§2.7).
        assert self._result is not None
        inv = zfs.DatasetInventory.from_zfs_list(
            self._zfs_list_local(), pinned_dataset=self._job.local_path
        )
        evict = [
            s.short
            for s in inv.snapshots
            if s.short.startswith(self._sync_snap_prefix)
            and s.short != keep_short
        ]
        if evict and subprocess.call(
            zfs.retention_destroy_argv(self._job.local_path, evict),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ):
            self._result.log.append(
                "WARNING: pruning local source sync snapshots failed (backup OK)"
            )

    def _apply_retention(self, chan: SshChannel, server_sends: bool) -> None:
        """Backup retention is always performed by whichever host OWNS the backup
        copy (AR-2§2.7), driven by the job's GFS policy (count-based, no wall clock).
        A None policy keeps everything. A prune failure is a WARNING, never a job
        failure: the data is already backed up, so we leave the run return code
        at the transfer's own result (AR-2§2.7)."""
        assert self._result is not None
        policy = self._job.zfs_retention
        if policy is None:  # keep everything — no pruning configured (AR-2§4.3.1)
            return
        if not server_sends:  # dump-push: the server owns the backup dataset
            proc = chan.popen(
                zfs.ZfsRetentionRequest(
                    job_name=self.name, action="dump"
                ).encode(),
                stdin=None,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            _, err = self._aborter.communicate(proc)
            if proc.returncode != 0:
                self._result.log.append(
                    "WARNING: retention prune failed (backup OK): "
                    + err.decode(errors="replace").strip()
                )
            return
        # dump-pull: the client owns the local backup dataset — local prune over
        # ALL its snapshots (replicas of the server's; no tool prefix), so
        # name_prefix=None. The agent path stays prefix-scoped (AR-2§2.7).
        inv = zfs.DatasetInventory.from_zfs_list(
            self._zfs_list_local(), pinned_dataset=self._job.local_path
        )
        evicted = zfs.select_for_retention(
            inv.snapshots,
            keep_last=policy.keep_last,
            keep_daily=policy.keep_daily,
            keep_weekly=policy.keep_weekly,
            keep_monthly=policy.keep_monthly,
            keep_yearly=policy.keep_yearly,
            name_prefix=None,
        )
        if evicted and subprocess.call(
            zfs.retention_destroy_argv(
                self._job.local_path, [s.short for s in evicted]
            )
        ):
            self._result.log.append(
                "WARNING: local retention prune failed (backup OK)"
            )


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
        *,
        aborter: Aborter | None = None,
    ) -> None:
        super().__init__(
            name, config.BackupType.RESTIC_B2, job, aborter=aborter
        )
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
            # Via the Aborter (process-group leader) so the wall-clock timeout
            # collapses restic and any child it spawns (AR-2§2.9); a timeout raises
            # JobTimeout out of here, never a nonzero return.
            rc = self._aborter.run(
                [str(script_path)],
                stdout=self._result.run.stdout,
                stderr=self._result.run.stderr,
            )
            if rc != 0:
                self._result.log.append(
                    f'ERROR: "{script_path}" failed with exit code {rc}'
                )
            self._result.run.returncode = rc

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
        used by `interactive` (AR-1§4.4). restic scripts need no cert or config
        path, so that argument is unused here."""
        local = Path(self._job.local_path)
        self._write_dump_script(dest, local)
        self._write_restore_script(dest, local)
