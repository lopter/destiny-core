"""rsync transport: the client argv builder and the server-side validator.

The client builder carries a base64 request marker via `--rsync-path`
(spec §3.6); the server-side `validate_server_command` is a default-deny,
rrsync-style validator (spec §3.7) used by `sshd-agent`. The dead non-mirror
builders from the old `dump/rsync.py` are gone. `BackupAction` is imported
from config.py (a leaf module) to avoid a job<->rsync import cycle (§2.3).
"""

import base64
import json
import re
import shlex

from collections.abc import Iterable
from pathlib import Path

from clan_destiny.backups import config

REQUEST_PREFIX = "clan-destiny-backups-request:"


class RsyncValidationError(Exception):
    pass


def server_has_sender(
    action: config.BackupAction,
    direction: config.BackupDirection,
) -> bool:
    """§3.5 matrix: the rsync *server* is the data sender (carries
    --sender) exactly for (dump, pull) and (restore, push)."""
    return (action, direction) in {
        (config.BackupAction.DUMP, config.BackupDirection.PULL),
        (config.BackupAction.RESTORE, config.BackupDirection.PUSH),
    }


def encode_request(job_name: str, action: config.BackupAction) -> str:
    payload = json.dumps(
        {"jobName": job_name, "action": action.value},
        separators=(",", ":"),
    )
    body = base64.urlsafe_b64encode(payload.encode()).decode("ascii")
    return REQUEST_PREFIX + body


def decode_request(marker: str) -> tuple[str, str]:
    """Returns (job_name, action_value); raises ValueError on any shape
    problem (bad prefix, bad base64, wrong object shape, unknown action)."""
    if not marker.startswith(REQUEST_PREFIX):
        raise ValueError("missing request prefix")
    try:
        raw = base64.urlsafe_b64decode(marker[len(REQUEST_PREFIX) :].encode())
        obj = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as ex:
        raise ValueError(f"undecodable request marker: {ex}") from ex
    match obj:
        case {"jobName": str(job_name), "action": ("dump" | "restore") as a}:
            return job_name, a
        case _:
            raise ValueError("malformed request object")


class RsyncCommands:
    def __init__(
        self,
        remote_host: str,
        local_path: str,
        remote_path: str,
        remote_port: int | None = None,
        remote_endpoint: str | None = None,
    ) -> None:
        self.remote_host = remote_host
        self.local_path = local_path
        self.remote_path = remote_path
        self.remote_port = remote_port
        # The SSH connection target; falls back to remote_host (the
        # identity) when unset, so endpoint=None is byte-identical to the
        # prior behaviour. See spec-addendum-remote-endpoint.md.
        self.remote_endpoint = remote_endpoint

    def _make_base(
        self,
        identity_files: Iterable[Path],
        marker: str,
    ) -> tuple[str, ...]:
        # ssh transport (no compression: rsync does it), plus the request
        # marker carried via --rsync-path so it surfaces in the server's
        # SSH_ORIGINAL_COMMAND.
        ssh_cmd = [
            "ssh",
            # Hermetic: read no ssh_config so ambient root config cannot
            # silently redirect the connection (§1.4.3). Passed in the same
            # combined-string style as the other options the rsh string splits.
            "-F none",
            "-o BatchMode=yes",
            "-o Compression=no",
            "-o ControlMaster=no",
            "-o VisualHostKey=no",
        ]
        for each in identity_files:
            ssh_cmd.append(f"-i {shlex.quote(str(each))}")
        if self.remote_port:
            ssh_cmd.append(f"-p {self.remote_port:d}")
        return (
            "rsync",
            "--archive",
            "--human-readable",
            "--numeric-ids",
            f"--rsh={' '.join(ssh_cmd)}",
            "--stats",
            f"--rsync-path={marker}",
        )

    def _make_src_dst(
        self,
        action: config.BackupAction,
        direction: config.BackupDirection,
    ) -> tuple[str, str]:
        # Realise the §3.5 data-flow column. server_has_sender == True means
        # data flows remote->local, so src=remote and dst=local. ssh dials
        # the endpoint when set, else the identity (remote_host); the
        # identity itself is unchanged — only the connection target moves.
        endpoint = self.remote_endpoint or self.remote_host
        remote = f"{endpoint}:{self.remote_path}"
        local = str(self.local_path)
        if server_has_sender(action, direction):
            return (remote, local)
        return (local, remote)

    def mirror_copy(
        self,
        action: config.BackupAction,
        direction: config.BackupDirection,
        identity_file: Path,
        certificate_file: Path,
        *,
        job_name: str,
    ) -> tuple[str, ...]:
        marker = encode_request(job_name, action)
        # The client always passes --delete for a mirror. rsync forwards it
        # to the server only when the client is the sender; when the client
        # is the receiver it applies --delete locally. So direction does NOT
        # gate it here — it gates what the SERVER sees, which the validator
        # accepts in either case.
        mirror_options = (
            "--hard-links",
            "--acls",
            "--xattrs",
            "--sparse",
            "--new-compress",
            "--delete",
        )
        return (
            self._make_base((identity_file, certificate_file), marker)
            + mirror_options
            + self._make_src_dst(action, direction)
        )


# Matches the single short-option cluster token rsync writes, tolerating the
# build-/negotiation-dependent trailing `e<blob>` (never string-compare it).
_SHORT = re.compile(r"^-[A-Za-z]*(e[0-9]*\.?[A-Za-z]*)?$")

# no-arg behaviour flags the server may legitimately receive.
#
# `--stats` is included because our client always passes it (`_make_base`),
# and rsync forwards it to the server so the server reports its own transfer
# statistics. Like the other entries it carries no path and cannot change
# rsync's mode, so it fits the §3.7 rule-4 "no-arg behaviour flag" class. (It
# is not named in the §3.7 prose, which did not account for the client base
# emitting it; allowing it is required for any real transfer to validate.)
_LONG_NOARG = {
    "--numeric-ids",
    "--new-compress",
    "--sparse",
    "--one-file-system",
    "--stats",
    "--delete",
    "--delete-before",
    "--delete-during",
    "--delete-delay",
    "--delete-after",
    "--delete-excluded",
    "--force",
}

# --<name>=<value> tuning options whose value must be purely numeric.
_LONG_NUMARG = {
    "--compress-level",
    "--bwlimit",
    "--block-size",
    "--max-delete",
    "--timeout",
    "--contimeout",
}


def validate_server_command(
    argv: list[str],
    *,
    action: config.BackupAction,
    direction: config.BackupDirection,
    remote_path: str,
) -> list[str]:
    """§3.7 default-deny validator.

    `argv` is `SSH_ORIGINAL_COMMAND` shlex-split with the marker token
    already popped. Returns ["rsync", *argv] on success; raises
    RsyncValidationError otherwise.
    """
    if not argv or argv[0] != "--server":
        raise RsyncValidationError("server command must start with --server")

    i = 1
    if i < len(argv) and argv[i] == "--sender":
        if not server_has_sender(action, direction):
            raise RsyncValidationError(
                "unexpected --sender for this action/direction"
            )
        i += 1
    elif server_has_sender(action, direction):
        raise RsyncValidationError("missing --sender for this action/direction")

    rest = argv[i:]
    # The two trailing positionals must be exactly '.' then remote_path.
    if len(rest) < 2 or rest[-2] != "." or rest[-1] != remote_path:
        raise RsyncValidationError(
            "trailing path must be '.' then the job's remote_path"
        )

    saw_short = False
    for tok in rest[:-2]:
        if tok == ".":
            raise RsyncValidationError("unexpected positional '.'")
        if _SHORT.match(tok) and not saw_short:
            saw_short = True
            continue
        if tok in _LONG_NOARG:
            continue
        name, _, value = tok.partition("=")
        if name in _LONG_NUMARG and value.isdigit():
            continue
        raise RsyncValidationError(f"rejected rsync option: {tok}")

    return ["rsync", *argv]
