"""SshChannel — one authenticated SSH transport reused for the several
forced-command ops a backup job issues (spec §1.4).

The certificate is presented once, at master setup; each op is a new session
channel that re-runs the forced `clan-destiny-backups sshd-agent` with its own
SSH_ORIGINAL_COMMAND (§1.4.1). The control socket lives under /run, 0700,
RAII-cleaned alongside `ssh -O exit` (§1.4.2).

SshChannel is transport-generic and reusable by future backup types: it owns
only the structural/hermetic options (`-F none`, BatchMode, the ControlMaster
machinery, the identity files). Backend-specific policy — e.g. zfs sets
`Compression=no` because `zfs send -c` already compresses — is passed in by the
caller via `ssh_options` (§1.4.3), never hardcoded here.

`-F none` makes every invocation hermetic: ssh reads NO config file (neither
`~/.ssh/config` nor `/etc/ssh/ssh_config`, ssh(1)), so behaviour is fully
determined by the explicit `-o` flags below — ambient root ssh_config cannot
alter the connection (§1.4.3).
"""

import os
import shutil
import subprocess
import tempfile

from collections.abc import Iterable, Sequence
from pathlib import Path
from types import TracebackType
from typing import IO, Self

from clan_destiny.backups.abort import Aborter

# What subprocess.Popen accepts for stdin/stdout/stderr: a redirection constant
# (subprocess.PIPE/DEVNULL are ints), an open file object (the gzip-capture pipe
# or another process's pipe, §2.4), or None (inherit). The skeleton typed these
# `int | None`, but the §2.4 pipeline must pass file objects, so widen to the
# real subprocess redirection type.
_Redirect = int | IO[bytes] | None


class SshChannel:
    """A ControlMaster-backed SSH transport.

    Usage:
        with SshChannel(dial_target=job.dial_target(),
                        identity_files=[private_key, cert],
                        ssh_options=["-o", "Compression=no"]) as chan:  # zfs policy
            rc = chan.popen(marker, stdin=None, stdout=pipe, stderr=err).wait()
    """

    def __init__(
        self,
        *,
        dial_target: str,
        identity_files: Iterable[Path],
        ssh_port: int | None = None,
        ssh_options: Sequence[str] = (),
        aborter: Aborter | None = None,
    ) -> None:
        self._dial_target = dial_target
        self._identity_files = list(identity_files)
        self._ssh_port = ssh_port
        # Backend-specific `-o` policy (e.g. zfs: ["-o", "Compression=no"]).
        # Kept out of SshChannel so the transport stays reusable (§1.4.3).
        self._ssh_options = list(ssh_options)
        # Every session op (the §2.4 pipeline ends, the list/retention ops) is
        # spawned through the Aborter as a process-group leader so the per-job
        # wall-clock timeout can kill it (§2.9). The master is NOT spawned
        # this way — it is reaped by `-O exit` in __exit__, never group-killed.
        # A standalone SshChannel gets a fresh, never-fired Aborter (a no-op).
        self._aborter = aborter if aborter is not None else Aborter()
        self._sock_dir: Path | None = None
        self._socket: Path | None = None

    # ---- lifecycle ------------------------------------------------------

    def __enter__(self) -> Self:
        # 0700 dir on tmpfs holds the control socket; the socket grants new
        # root-principal sessions, so it is as sensitive as the cert (§1.4.2).
        self._sock_dir = Path(
            tempfile.mkdtemp(prefix="clan-destiny-backups-ctl", dir=_run_dir())
        )
        os.chmod(self._sock_dir, 0o700)
        self._socket = self._sock_dir / "ctl.sock"
        master = [
            "ssh",
            "-F", "none",              # hermetic: read no ssh_config (§1.4.3)
            "-M", "-N", "-f",          # master, no remote command, background after auth
            "-S", str(self._socket),
            "-o", "ControlPersist=60", # idle timeout; never fires while a channel is active
            "-o", "BatchMode=yes",     # never prompt
            "-o", "ExitOnForwardFailure=yes",
            # Liveness guards (§1.4, the dead-peer-hang fix). ConnectTimeout
            # bounds the initial TCP+auth; ServerAlive* run OVER the encrypted
            # channel and DO fire during an active-but-stalled transfer (unlike
            # ControlPersist, which only counts idle time) — so a silently-dead
            # peer (NAT idle eviction, a black-holed link) tears the master down
            # in ~3 min instead of hanging the job forever. These are STRUCTURAL
            # (every backend wants them), so they live here, not in ssh_options.
            "-o", "ConnectTimeout=30",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=6",
            "-o", "TCPKeepAlive=yes",
            *self._ssh_options,        # backend policy (zfs: Compression=no)
        ]
        for ident in self._identity_files:
            master += ["-i", str(ident)]
        if self._ssh_port is not None:
            master += ["-p", str(self._ssh_port)]
        master.append(self._dial_target)
        rc = subprocess.call(master)
        if rc != 0 or not self._control_alive():
            self.__exit__(None, None, None)
            raise SshChannelError(
                f"could not open SSH master to {self._dial_target}"
            )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._socket is not None:
            subprocess.call(
                ["ssh", "-F", "none", "-S", str(self._socket),
                 "-O", "exit", self._dial_target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        if self._sock_dir is not None:
            shutil.rmtree(self._sock_dir, ignore_errors=True)
        self._socket = None
        self._sock_dir = None

    # ---- ops ------------------------------------------------------------

    def _control_alive(self) -> bool:
        assert self._socket is not None
        return (
            subprocess.call(
                ["ssh", "-F", "none", "-S", str(self._socket),
                 "-O", "check", self._dial_target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            == 0
        )

    def base_ssh_argv(self) -> list[str]:
        assert self._socket is not None
        # -F none again: a session channel still parses config for some keys,
        # and uniform hermeticity is cheap (§1.4.3).
        return ["ssh", "-F", "none", "-S", str(self._socket), self._dial_target]

    def popen(
        self,
        request_marker: str,
        *,
        stdin: _Redirect,
        stdout: _Redirect,
        stderr: _Redirect,
    ) -> subprocess.Popen[bytes]:
        """Open one session channel carrying `request_marker` as its command.

        The server's cert forces `clan-destiny-backups sshd-agent`, so the
        marker is ignored as a command but recorded in this channel's
        SSH_ORIGINAL_COMMAND (§3.2/§3.4). Returns the Popen so the caller can
        wire it into a zfs send/receive pipeline (§2.4); the marker is passed as
        a single argv element (no shell), so it needs no quoting.
        """
        argv = self.base_ssh_argv() + [request_marker]
        # Spawned as a process-group leader and registered with the Aborter so
        # the wall-clock timeout (§2.9) can collapse this session — and the
        # remote forced-command it drives — without orphaning anything. Killing
        # it does NOT touch the persistent master (a separate `-f` daemon).
        return self._aborter.spawn(
            argv, stdin=stdin, stdout=stdout, stderr=stderr
        )


# ---- helpers (defined after their caller, the step-down rule) ------------


class SshChannelError(Exception):
    pass


def _run_dir() -> str:
    # Same placement/override as ssh_ca._run_dir (ssh_ca.py:24-25): /run in
    # production; CLAN_DESTINY_BACKUPS_RUNDIR only so non-root tests can target
    # a writable tmpfs.
    return os.environ.get("CLAN_DESTINY_BACKUPS_RUNDIR", "/run")
