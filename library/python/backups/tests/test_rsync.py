# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Pure unit tests for rsync.py (spec AR-1§7.5). No fixtures, no doubles, no I/O.

They pin the AR-1§3.5 matrix, the request marker round-trip, and the default-deny
validator (AR-1§3.7).
"""

import base64

import pytest

from pathlib import Path
from typing import NamedTuple

from clan_destiny.backups import rsync
from clan_destiny.backups.config import BackupAction, BackupDirection

DUMP, RESTORE = BackupAction.DUMP, BackupAction.RESTORE
PUSH, PULL = BackupDirection.PUSH, BackupDirection.PULL
MATRIX = [(DUMP, PUSH), (DUMP, PULL), (RESTORE, PUSH), (RESTORE, PULL)]
MATRIX_IDS = ["dump-push", "dump-pull", "restore-push", "restore-pull"]

# A representative, build-/negotiation-dependent server short-option cluster.
SHORT = "-logDtpAXrSe.iLsfCIvu"


class SenderCase(NamedTuple):
    action: BackupAction
    direction: BackupDirection
    expected: bool


_SENDER_CASES: dict[str, SenderCase] = {
    "dump-push": SenderCase(DUMP, PUSH, False),
    "dump-pull": SenderCase(DUMP, PULL, True),
    "restore-push": SenderCase(RESTORE, PUSH, True),
    "restore-pull": SenderCase(RESTORE, PULL, False),
}


@pytest.mark.parametrize(
    "action,direction,expected",
    tuple(_SENDER_CASES.values()),
    ids=tuple(_SENDER_CASES),
)
def test_server_has_sender_matrix(
    action: BackupAction,
    direction: BackupDirection,
    expected: bool,
) -> None:
    assert rsync.server_has_sender(action, direction) is expected


@pytest.mark.parametrize("action,direction", MATRIX, ids=MATRIX_IDS)
def test_request_marker_roundtrip(
    action: BackupAction,
    direction: BackupDirection,
) -> None:
    marker = rsync.encode_request("job-1", action)
    assert marker.startswith(rsync.REQUEST_PREFIX)
    name, act = rsync.decode_request(marker)
    assert name == "job-1"
    assert act == action.value


_TAMPERED_MARKERS: dict[str, str] = {
    "no-prefix-colon": "clan-destiny-backups-request",
    "wrong-prefix": "wrong-prefix:" + base64.urlsafe_b64encode(b"{}").decode(),
    "bad-base64": rsync.REQUEST_PREFIX + "!!!not-base64!!!",
    "no-action": rsync.REQUEST_PREFIX
    + base64.urlsafe_b64encode(b'{"jobName":"x"}').decode(),
    "bad-action": rsync.REQUEST_PREFIX
    + base64.urlsafe_b64encode(b'{"jobName":"x","action":"frob"}').decode(),
}


@pytest.mark.parametrize(
    "marker", tuple(_TAMPERED_MARKERS.values()), ids=tuple(_TAMPERED_MARKERS)
)
def test_decode_request_rejects_tampering(marker: str) -> None:
    with pytest.raises(ValueError):
        rsync.decode_request(marker)


def _server_argv(
    *,
    sender: bool,
    path: str,
    extra: list[str] | None = None,
) -> list[str]:
    head = ["--server"] + (["--sender"] if sender else [])
    return head + [SHORT] + (extra or []) + [".", path]


@pytest.mark.parametrize("action,direction", MATRIX, ids=MATRIX_IDS)
def test_validate_accepts_each_matrix_cell(
    action: BackupAction,
    direction: BackupDirection,
) -> None:
    argv = _server_argv(
        sender=rsync.server_has_sender(action, direction), path="/d"
    )
    out = rsync.validate_server_command(
        argv, action=action, direction=direction, remote_path="/d"
    )
    assert out[0] == "rsync"
    assert out[-2:] == [".", "/d"]


def test_validate_rejects_wrong_sender_direction() -> None:
    # push-dump: server is the receiver, so --sender must be absent.
    with pytest.raises(rsync.RsyncValidationError):
        rsync.validate_server_command(
            _server_argv(sender=True, path="/d"),
            action=DUMP,
            direction=PUSH,
            remote_path="/d",
        )


def test_validate_rejects_path_outside_job() -> None:
    with pytest.raises(rsync.RsyncValidationError):
        rsync.validate_server_command(
            _server_argv(sender=False, path="/etc/shadow"),
            action=DUMP,
            direction=PUSH,
            remote_path="/d",
        )


@pytest.mark.parametrize(
    "bad",
    [
        "--rsync-path=/x",
        "--files-from=/x",
        "--log-file=/x",
        "--link-dest=/x",
        "--temp-dir=/x",
        "--config=/x",
        "--bwlimit=abc",
        "--foo",
        "-e",
    ],
    ids=["rsync-path", "files-from", "log-file", "link-dest", "temp-dir",
         "config", "bwlimit-nonnumeric", "unknown-long", "dash-e"],
)
def test_validate_rejects_dangerous_or_unknown_options(bad: str) -> None:
    argv = _server_argv(sender=False, path="/d", extra=[bad])
    with pytest.raises(rsync.RsyncValidationError):
        rsync.validate_server_command(
            argv, action=DUMP, direction=PUSH, remote_path="/d"
        )


@pytest.mark.parametrize(
    "ok",
    [
        "--numeric-ids",
        "--new-compress",
        "--delete",
        "--sparse",
        "--bwlimit=1000",
        "--compress-level=3",
    ],
    ids=["numeric-ids", "new-compress", "delete", "sparse", "bwlimit",
         "compress-level"],
)
def test_validate_accepts_allowlisted_tuning(ok: str) -> None:
    argv = _server_argv(sender=False, path="/d", extra=[ok])
    out = rsync.validate_server_command(
        argv, action=DUMP, direction=PUSH, remote_path="/d"
    )
    assert ok in out


# --- remote_endpoint: SSH target decoupled from identity --------------------
# (addendum: spec-addendum-remote-endpoint.md)

ID = Path("/k/host")
CERT = Path("/k/cert")


def _remote_token(argv: tuple[str, ...]) -> str:
    # The single `host:path` token (the only token containing a ':' that is
    # not an --rsh/option value); it is the last positional for a push.
    return next(tok for tok in argv if ":" in tok and not tok.startswith("--"))


def test_mirror_copy_dials_remote_host_when_no_endpoint() -> None:
    cmd = rsync.RsyncCommands("peer", "/srv/data", "/backups/data")
    argv = cmd.mirror_copy(DUMP, PUSH, ID, CERT, job_name="j")
    assert _remote_token(argv) == "peer:/backups/data"


def test_mirror_copy_dials_endpoint_when_set() -> None:
    cmd = rsync.RsyncCommands(
        "peer",
        "/srv/data",
        "/backups/data",
        remote_endpoint="[2001:db8::1]",
    )
    argv = cmd.mirror_copy(DUMP, PUSH, ID, CERT, job_name="j")
    # ssh dials the endpoint, not the identity.
    assert _remote_token(argv) == "[2001:db8::1]:/backups/data"
    assert "peer:" not in " ".join(argv)


def test_endpoint_does_not_change_identity_marker() -> None:
    # The request marker (the sshd-agent authz identity) is derived from the
    # job name, never the connection target, so it is identical with or
    # without an endpoint.
    base = rsync.RsyncCommands("peer", "/srv/data", "/backups/data")
    routed = rsync.RsyncCommands(
        "peer",
        "/srv/data",
        "/backups/data",
        remote_endpoint="[2001:db8::1]",
    )
    marker = "--rsync-path=" + rsync.encode_request("j", DUMP)
    a = base.mirror_copy(DUMP, PUSH, ID, CERT, job_name="j")
    b = routed.mirror_copy(DUMP, PUSH, ID, CERT, job_name="j")
    assert marker in a and marker in b


@pytest.mark.parametrize("action,direction", MATRIX, ids=MATRIX_IDS)
def test_endpoint_none_is_byte_identical(
    action: BackupAction,
    direction: BackupDirection,
) -> None:
    # endpoint=None (and the endpoint kwarg omitted entirely) must produce
    # the exact same argv the prior code did — across the full matrix.
    omitted = rsync.RsyncCommands("peer", "/srv/data", "/backups/data")
    explicit_none = rsync.RsyncCommands(
        "peer", "/srv/data", "/backups/data", remote_endpoint=None
    )
    a = omitted.mirror_copy(action, direction, ID, CERT, job_name="j")
    b = explicit_none.mirror_copy(action, direction, ID, CERT, job_name="j")
    assert a == b
    # And the remote token still names the identity host.
    assert "peer:/backups/data" == _remote_token(a)
