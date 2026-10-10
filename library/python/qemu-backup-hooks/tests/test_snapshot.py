# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the snapshot/commit pure logic.

A scripted fake QMPClient serves canned `query-block` returns and `execute`
results so the device lookup, the refuse-to-stack-overlays guard, the
active-commit state machine, and dangling-overlay detection are exercised
without a VM.
"""

from pathlib import Path
from typing import Any, cast

import pytest

from clan_destiny.qemu_backup_hooks import qmp, snapshot

BASE = "/stash/volumes/qemu-etke-cc/disk.raw"
OVERLAY = "/stash/volumes/qemu-etke-cc/.clan-destiny-backup-overlay.qcow2"


def _client(fake: "_FakeClient") -> qmp.QMPClient:
    """Present the duck-typed fake as a QMPClient for the typed snapshot API."""
    return cast(qmp.QMPClient, fake)


def _query_block_on_base() -> list[dict[str, Any]]:
    """query-block when the device's active layer IS the base image."""
    return [
        {
            "device": "virtio0",
            "inserted": {
                "file": BASE,
                "image": {"filename": BASE},
            },
        }
    ]


def _query_block_with_overlay() -> list[dict[str, Any]]:
    """query-block when an overlay is active on top of the base."""
    return [
        {
            "device": "virtio0",
            "inserted": {
                "file": OVERLAY,
                "image": {
                    "filename": OVERLAY,
                    "backing-image": {"filename": BASE},
                },
            },
        }
    ]


class _FakeClient:
    """Serves a queue of `query-block` returns and canned event/command
    results. `calls` records (command, arguments) for assertions."""

    def __init__(
        self,
        *,
        query_block: list[list[dict[str, Any]]],
        events: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._query_block = list(query_block)
        self._events = events or {}
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def execute(
        self,
        command: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append((command, arguments))
        if command == "query-block":
            if len(self._query_block) > 1:
                return self._query_block.pop(0)
            return self._query_block[0]
        return {}

    def wait_for_event(self, name: str) -> dict[str, Any]:
        if name not in self._events:
            raise AssertionError(f"unexpected wait_for_event({name})")
        return self._events[name]


def test_find_device_matches_base_when_active() -> None:
    dev = snapshot.find_device_for_image(_query_block_on_base(), BASE)
    assert dev.device == "virtio0"
    assert dev.active_file == BASE
    assert not snapshot.overlay_is_active(dev, BASE)


def test_find_device_matches_base_in_backing_chain() -> None:
    dev = snapshot.find_device_for_image(_query_block_with_overlay(), BASE)
    assert dev.device == "virtio0"
    assert dev.active_file == OVERLAY
    assert snapshot.overlay_is_active(dev, BASE)


def test_find_device_missing_raises() -> None:
    with pytest.raises(snapshot.SnapshotError, match="no QEMU block device"):
        snapshot.find_device_for_image(_query_block_on_base(), "/other.raw")


def test_create_overlay_happy_path() -> None:
    client = _FakeClient(
        query_block=[_query_block_on_base(), _query_block_with_overlay()],
    )
    dev = snapshot.create_overlay(
        _client(client),
        base_image=BASE,
        overlay_file=OVERLAY,
    )
    assert dev.active_file == OVERLAY
    snap_calls = [c for c in client.calls if c[0] == "blockdev-snapshot-sync"]
    assert len(snap_calls) == 1
    args = snap_calls[0][1]
    assert args is not None
    assert args["device"] == "virtio0"
    assert args["snapshot-file"] == OVERLAY
    assert args["format"] == "qcow2"
    assert args["snapshot-node-name"] == snapshot.OVERLAY_NODE_NAME


def test_create_overlay_refuses_to_stack() -> None:
    # An overlay is already active: creating a second is refused (fail closed).
    client = _FakeClient(query_block=[_query_block_with_overlay()])
    with pytest.raises(snapshot.SnapshotError, match="already has an overlay"):
        snapshot.create_overlay(
            _client(client),
            base_image=BASE,
            overlay_file=OVERLAY,
        )
    assert not any(c[0] == "blockdev-snapshot-sync" for c in client.calls)


def test_create_overlay_removes_orphaned_file_only_when_on_base(
    tmp_path: Path,
) -> None:
    # device IS on the base, and a stale overlay file from a dead prior run is
    # present: it is orphaned debris and must be removed so the snapshot can
    # proceed (blockdev-snapshot-sync would otherwise fail on the existing
    # file).
    overlay = tmp_path / "overlay.qcow2"
    overlay.write_text("stale")
    client = _FakeClient(
        query_block=[_query_block_on_base(), _query_block_with_overlay()],
    )
    snapshot.create_overlay(
        _client(client),
        base_image=BASE,
        overlay_file=str(overlay),
    )
    assert not overlay.exists()  # orphaned file removed
    assert any(c[0] == "blockdev-snapshot-sync" for c in client.calls)


def test_create_overlay_does_not_unlink_live_overlay_file(
    tmp_path: Path,
) -> None:
    # REGRESSION: device is live on an overlay (a prior run died after the
    # snapshot). create_overlay must refuse AND must NOT unlink the overlay
    # file — unlinking an in-use overlay orphans the inode and loses every
    # post-snapshot guest write on the next QEMU restart.
    overlay = tmp_path / "overlay.qcow2"
    overlay.write_text("LIVE OVERLAY -- guest is writing here")
    client = _FakeClient(query_block=[_query_block_with_overlay()])
    with pytest.raises(snapshot.SnapshotError, match="already has an overlay"):
        snapshot.create_overlay(
            _client(client),
            base_image=BASE,
            overlay_file=str(overlay),
        )
    assert overlay.exists()  # the live overlay file was NOT touched
    assert overlay.read_text() == "LIVE OVERLAY -- guest is writing here"
    assert not any(c[0] == "blockdev-snapshot-sync" for c in client.calls)


def test_create_overlay_orphan_unlink_error_fails_closed(
    tmp_path: Path,
) -> None:
    # device on base, but the orphaned overlay path is a non-empty DIRECTORY
    # (os.unlink raises): fail closed rather than letting snapshot-sync hit it.
    overlay_dir = tmp_path / "overlay.qcow2"
    overlay_dir.mkdir()
    (overlay_dir / "occupied").write_text("x")
    client = _FakeClient(query_block=[_query_block_on_base()])
    with pytest.raises(snapshot.SnapshotError, match="orphaned overlay"):
        snapshot.create_overlay(
            _client(client),
            base_image=BASE,
            overlay_file=str(overlay_dir),
        )
    assert not any(c[0] == "blockdev-snapshot-sync" for c in client.calls)


def test_create_overlay_propagates_qmp_error() -> None:
    class _ErrClient(_FakeClient):
        def execute(
            self,
            command: str,
            arguments: dict[str, Any] | None = None,
        ) -> Any:
            if command == "blockdev-snapshot-sync":
                raise qmp.QMPError("nope")
            return super().execute(command, arguments)

    client = _ErrClient(query_block=[_query_block_on_base()])
    with pytest.raises(snapshot.SnapshotError, match="blockdev-snapshot-sync"):
        snapshot.create_overlay(
            _client(client),
            base_image=BASE,
            overlay_file=OVERLAY,
        )


def test_commit_overlay_happy_path() -> None:
    # query-block: 1) overlay active (find target), 2) base active (verify).
    client = _FakeClient(
        query_block=[
            _query_block_with_overlay(),
            _query_block_on_base(),
        ],
        events={
            "BLOCK_JOB_READY": {
                "event": "BLOCK_JOB_READY",
                "data": {"device": "clan-destiny-backup-commit"},
            },
            "BLOCK_JOB_COMPLETED": {
                "event": "BLOCK_JOB_COMPLETED",
                "data": {"device": "clan-destiny-backup-commit"},
            },
        },
    )
    snapshot.commit_overlay(_client(client), base_image=BASE)
    commands = [c[0] for c in client.calls]
    assert "block-commit" in commands
    assert "block-job-complete" in commands


def test_commit_overlay_noop_when_on_base() -> None:
    client = _FakeClient(query_block=[_query_block_on_base()])
    snapshot.commit_overlay(_client(client), base_image=BASE)
    assert not any(c[0] == "block-commit" for c in client.calls)


def test_commit_overlay_detects_dangling_overlay() -> None:
    # After the completion event, query-block still shows the overlay active:
    # the commit silently failed to switch back -> SnapshotError (dangling).
    client = _FakeClient(
        query_block=[
            _query_block_with_overlay(),
            _query_block_with_overlay(),
        ],
        events={
            "BLOCK_JOB_READY": {
                "event": "BLOCK_JOB_READY",
                "data": {"device": "clan-destiny-backup-commit"},
            },
            "BLOCK_JOB_COMPLETED": {
                "event": "BLOCK_JOB_COMPLETED",
                "data": {"device": "clan-destiny-backup-commit"},
            },
        },
    )
    with pytest.raises(snapshot.SnapshotError, match="dangling"):
        snapshot.commit_overlay(_client(client), base_image=BASE)


def test_commit_overlay_job_error_raises() -> None:
    client = _FakeClient(
        query_block=[_query_block_with_overlay()],
        events={
            "BLOCK_JOB_READY": {
                "event": "BLOCK_JOB_READY",
                "data": {"device": "clan-destiny-backup-commit"},
            },
            "BLOCK_JOB_COMPLETED": {
                "event": "BLOCK_JOB_COMPLETED",
                "data": {
                    "device": "clan-destiny-backup-commit",
                    "error": "Input/output error",
                },
            },
        },
    )
    with pytest.raises(snapshot.SnapshotError, match="failed"):
        snapshot.commit_overlay(_client(client), base_image=BASE)
