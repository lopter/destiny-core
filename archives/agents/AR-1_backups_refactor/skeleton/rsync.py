# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for clan_destiny/backups/rsync.py (spec §3.5-§3.7).

Client builder gains the base64 request marker; a default-deny validator for the
server-side argv is added; the dead non-mirror builders are deleted.
BackupAction is imported from config.py (leaf module) to avoid a job<->rsync
import cycle (§2.3).
"""

import base64
import json
import re
import shlex

from pathlib import Path

from clan_destiny.backups import config

REQUEST_PREFIX = "clan-destiny-backups-request:"


class RsyncValidationError(Exception):
    pass


def server_has_sender(action: config.BackupAction, direction: config.BackupDirection) -> bool:
    """§3.5 matrix: the rsync *server* is the data sender (carries --sender)."""
    return (action, direction) in {
        (config.BackupAction.DUMP, config.BackupDirection.PULL),
        (config.BackupAction.RESTORE, config.BackupDirection.PUSH),
    }


def encode_request(job_name: str, action: config.BackupAction) -> str:
    payload = json.dumps({"jobName": job_name, "action": action.value}, separators=(",", ":"))
    return REQUEST_PREFIX + base64.urlsafe_b64encode(payload.encode()).decode("ascii")


def decode_request(marker: str) -> tuple[str, str]:
    """Returns (job_name, action_value). Raises ValueError on any shape problem."""
    if not marker.startswith(REQUEST_PREFIX):
        raise ValueError("missing request prefix")
    raw = base64.urlsafe_b64decode(marker[len(REQUEST_PREFIX):].encode())
    obj = json.loads(raw)
    match obj:
        case {"jobName": str(job_name), "action": ("dump" | "restore") as action}:
            return job_name, action
        case _:
            raise ValueError("malformed request object")


class RsyncCommands:
    def __init__(self, remote_host: str, local_path: str, remote_path: str,
                 remote_port: int | None = None) -> None:
        self.remote_host = remote_host
        self.local_path = local_path
        self.remote_path = remote_path
        self.remote_port = remote_port

    def _make_base(self, identity_files, marker: str) -> tuple[str, ...]:
        # As dump/rsync.py:23-43 (ssh -i key -i cert, BatchMode, no compression),
        # plus the request marker carried via --rsync-path.
        ssh_cmd = ["ssh", "-o BatchMode=yes", "-o Compression=no",
                   "-o ControlMaster=no", "-o VisualHostKey=no"]
        for each in identity_files:
            ssh_cmd.append(f"-i {shlex.quote(str(each))}")
        if self.remote_port:
            ssh_cmd.append(f"-p {self.remote_port:d}")
        return (
            "rsync", "--archive", "--human-readable", "--numeric-ids",
            f"--rsh={' '.join(ssh_cmd)}", "--stats",
            f"--rsync-path={marker}",
        )

    def _make_src_dst(self, action: config.BackupAction,
                      direction: config.BackupDirection) -> tuple[str, str]:
        # Realise the §3.5 data-flow column. remote endpoint is host:remote_path.
        remote = f"{self.remote_host}:{self.remote_path}"
        local = str(self.local_path)
        # server_has_sender == True => data flows remote->local => src=remote, dst=local
        if server_has_sender(action, direction):
            return (remote, local)
        return (local, remote)

    def mirror_copy(self, action: config.BackupAction, direction: config.BackupDirection,
                    identity_file: Path, certificate_file: Path, *, job_name: str) -> tuple[str, ...]:
        marker = encode_request(job_name, action)
        # The client ALWAYS passes --delete for a mirror (as the original
        # dump/rsync.py:69 did). rsync forwards it to the server only when the
        # client is the sender (options.c:2807-2831); when the client is the
        # receiver it applies --delete locally. So direction does NOT gate it
        # here — it gates what the SERVER sees (the §3.5 "reaches server" column),
        # which sshd-agent's validator allows in either case.
        mirror_options = (
            "--hard-links", "--acls", "--xattrs", "--sparse", "--new-compress",
            "--delete",
        )
        return (
            self._make_base((identity_file, certificate_file), marker)
            + mirror_options
            + self._make_src_dst(action, direction)
        )


def validate_server_command(argv: list[str], *, action: config.BackupAction,
                            direction: config.BackupDirection, remote_path: str) -> list[str]:
    """§3.7. `argv` = SSH_ORIGINAL_COMMAND shlex.split with the marker popped.

    Returns ["rsync", *argv] on success; raises RsyncValidationError otherwise.
    """
    SHORT = re.compile(r"^-[A-Za-z]*(e[0-9]*\.?[A-Za-z]*)?$")
    LONG_NOARG = {
        "--numeric-ids", "--new-compress", "--sparse", "--one-file-system",
        "--delete", "--delete-before", "--delete-during", "--delete-delay",
        "--delete-after", "--delete-excluded", "--force",
    }
    LONG_NUMARG = {"--compress-level", "--bwlimit", "--block-size",
                   "--max-delete", "--timeout", "--contimeout"}

    if not argv or argv[0] != "--server":
        raise RsyncValidationError("server command must start with --server")
    i = 1
    if i < len(argv) and argv[i] == "--sender":
        if not server_has_sender(action, direction):
            raise RsyncValidationError("unexpected --sender for this action/direction")
        i += 1
    elif server_has_sender(action, direction):
        raise RsyncValidationError("missing --sender for this action/direction")

    saw_short = False
    rest = argv[i:]
    # The two trailing positionals must be exactly '.' and remote_path.
    if len(rest) < 2 or rest[-2] != "." or rest[-1] != remote_path:
        raise RsyncValidationError("trailing path must be '.' then the job's remote_path")
    for tok in rest[:-2]:
        if tok == ".":
            raise RsyncValidationError("unexpected positional '.'")
        if SHORT.match(tok) and not saw_short:
            saw_short = True
            continue
        if tok in LONG_NOARG:
            continue
        name, _, value = tok.partition("=")
        if name in LONG_NUMARG and value.isdigit():
            continue
        raise RsyncValidationError(f"rejected rsync option: {tok}")

    return ["rsync", *argv]
