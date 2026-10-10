# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""SshChannel — one authenticated SSH transport reused for the several
forced-command ops a backup job issues (spec AR-2§1.4).

The certificate is presented once, at master setup; each op is a new session
channel that re-runs the forced `clan-destiny-backups sshd-agent` with its own
SSH_ORIGINAL_COMMAND (AR-2§1.4.1). The control socket lives under /run, 0700,
RAII-cleaned alongside `ssh -O exit` (AR-2§1.4.2).

SshChannel is transport-generic and reusable by future backup types: it owns
only the structural/hermetic options (`-F none`, BatchMode, the ControlMaster
machinery, the identity files). Backend-specific policy — e.g. zfs sets
`Compression=no` because `zfs send -c` already compresses — is passed in by the
caller via `ssh_options` (AR-2§1.4.3), never hardcoded here.

`-F none` makes every invocation hermetic: ssh reads NO config file (neither
`~/.ssh/config` nor `/etc/ssh/ssh_config`, ssh(1)), so behaviour is fully
determined by the explicit `-o` flags below — ambient root ssh_config cannot
alter the connection (AR-2§1.4.3).
"""

import shutil
import subprocess
import tempfile

from collections.abc import Iterable, Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

from clan_destiny.backups import utils
from clan_destiny.backups.abort import Aborter


class SshChannel:
    """A ControlMaster-backed SSH transport.

    Usage:
        with SshChannel(dial_target=job.dial_target(),
                        identity_files=[private_key, cert],
                        ssh_options=["-o", "Compression=no"]) as chan:  # zfs policy
            rc = chan.popen(marker, stdin=None, stdout=pipe, stderr=err).wait()
    """

    # The control-socket dir name prefix (AR-2§1.4.2). Used both to mkdtemp a fresh
    # master's dir and to glob for orphans in sweep_stale_masters(), so the two
    # MUST agree — one constant keeps them in lockstep.
    _CTL_PREFIX = "clan-destiny-backups-ctl"
    # The control socket inside that dir.
    _SOCKET_NAME = "ctl.sock"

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
        # Kept out of SshChannel so the transport stays reusable (AR-2§1.4.3).
        self._ssh_options = list(ssh_options)
        # Every session op (the AR-2§2.4 pipeline ends, the list/retention ops) is
        # spawned through the Aborter as a process-group leader so the per-job
        # wall-clock timeout can kill it (AR-2§2.9). The master is NOT spawned
        # this way — it is reaped by `-O exit` in __exit__, never group-killed.
        # A standalone SshChannel gets a fresh, never-fired Aborter (a no-op).
        self._aborter = aborter if aborter is not None else Aborter()
        self._sock_dir: Path | None = None
        self._socket: Path | None = None

    # ---- lifecycle ------------------------------------------------------

    def __enter__(self) -> Self:
        # The dir on tmpfs holds the control socket; the socket grants new
        # root-principal sessions, so it is as sensitive as the cert (AR-2§1.4.2).
        # mkdtemp already creates it 0700 (atomic, owner-only) — no chmod needed.
        self._sock_dir = Path(
            tempfile.mkdtemp(prefix=self._CTL_PREFIX, dir=utils.run_dir())
        )
        self._socket = self._sock_dir / self._SOCKET_NAME
        master = [
            "ssh",
            "-F", "none",              # hermetic: read no ssh_config (AR-2§1.4.3)
            "-M", "-N", "-f",          # master, no remote command, background after auth
            "-S", str(self._socket),
            "-o", "ControlPersist=60", # idle timeout; never fires while a channel is active
            "-o", "BatchMode=yes",     # never prompt
            "-o", "ExitOnForwardFailure=yes",
            # Liveness guards (AR-2§1.4, the dead-peer-hang fix). ConnectTimeout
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

    @classmethod
    def sweep_stale_masters(cls) -> None:
        """Reap ONLY provably-dead orphaned ControlMaster sockets at startup
        (AR-2§1.4.2). A SIGKILL (OOM killer, `systemctl kill -s KILL`) skips
        `__exit__`, leaving a `clan-destiny-backups-ctl*` dir whose backgrounded
        master can survive holding a live root-principal transport. This is
        SshChannel-specific cleanup, so it lives with the class that creates the
        sockets, not in the orchestrator.

        Because the job lock is per-DATASET, several `clan-destiny-backups`
        invocations legitimately run concurrently, each with its OWN live control
        socket — so this must NEVER blanket-wipe (safety #3). It acts only on a
        socket that FAILS `ssh -O check` (a dead master) and leaves every live
        socket untouched: a live socket is either a concurrent run (must keep) or
        a live orphan (bounded by ControlPersist/ServerAlive, AR-2§1.4). Best-effort;
        never raises into the run.
        """
        for ctl_dir in utils.run_dir().glob(f"{cls._CTL_PREFIX}*"):
            socket = ctl_dir / cls._SOCKET_NAME
            # One is_socket() check replaces the old isdir()+exists() pair: it is
            # False for a non-dir match, a dir still mid-setup, or a crash before
            # socket creation — none of which is a live credential. Only a real
            # (even orphaned) master leaves a genuine socket file behind.
            if not socket.is_socket():
                continue
            # `-O check` queries the control socket directly (no network); the
            # host arg is vestigial when -S is explicit. Non-zero exit => dead.
            alive = (
                subprocess.call(
                    ["ssh", "-F", "none", "-S", str(socket),
                     "-O", "check", "localhost"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                == 0
            )
            if alive:
                continue  # concurrent run or bounded live orphan — leave it
            subprocess.call(
                ["ssh", "-F", "none", "-S", str(socket),
                 "-O", "exit", "localhost"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            shutil.rmtree(ctl_dir, ignore_errors=True)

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
        # and uniform hermeticity is cheap (AR-2§1.4.3).
        return ["ssh", "-F", "none", "-S", str(self._socket), self._dial_target]

    def popen(
        self,
        request_marker: str,
        *,
        stdin: utils.Redirect,
        stdout: utils.Redirect,
        stderr: utils.Redirect,
    ) -> subprocess.Popen[bytes]:
        """Open one session channel carrying `request_marker` as its command.

        The server's cert forces `clan-destiny-backups sshd-agent`, so the
        marker is ignored as a command but recorded in this channel's
        SSH_ORIGINAL_COMMAND (AR-2§3.2/AR-2§3.4). Returns the Popen so the caller can
        wire it into a zfs send/receive pipeline (AR-2§2.4); the marker is passed as
        a single argv element (no shell), so it needs no quoting.
        """
        argv = self.base_ssh_argv() + [request_marker]
        # Spawned as a process-group leader and registered with the Aborter so
        # the wall-clock timeout (AR-2§2.9) can collapse this session — and the
        # remote forced-command it drives — without orphaning anything. Killing
        # it does NOT touch the persistent master (a separate `-f` daemon).
        return self._aborter.spawn(
            argv, stdin=stdin, stdout=stdout, stderr=stderr
        )


# ---- helpers (defined after their caller, the step-down rule) ------------


class SshChannelError(Exception):
    pass
