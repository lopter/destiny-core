# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Live external-snapshot + active block-commit of a QEMU raw disk image.

The etke-cc VM runs a single raw image (`/stash/volumes/qemu-etke-cc/disk.raw`,
attached `format=raw,if=virtio,cache=none,aio=native`) on a Btrfs subvolume
with CoW disabled, and exposes only a QMP socket (no qemu-guest-agent). So
neither a ZFS/Btrfs filesystem snapshot nor a guest fsfreeze is available; the
correct, QEMU-native way to obtain a quiescent copy of the base image is a live
external snapshot:

  1. `blockdev-snapshot-sync` creates a qcow2 overlay backed by the base and
     re-points the device at the overlay. QEMU flushes and reopens the base
     read-only (qemu `blockdev.c` external_snapshot_commit), so the base file
     stops receiving writes and is safe to rsync.
  2. rsync copies the now-quiescent base.
  3. `block-commit` (an *active* commit, because the overlay is the layer the
     guest writes to) merges the overlay's writes back into the base. An active
     commit emits `BLOCK_JOB_READY`; we then `block-job-complete` and wait for
     `BLOCK_JOB_COMPLETED`, after which the device is back on the base and the
     overlay can be deleted.

This is crash-consistent (the guest filesystem is journaled), not
fs-consistent: without a guest agent we cannot fsfreeze. That is acceptable for
this VM and is documented for the operator. The dangling-overlay failure mode
(a crash between snapshot and commit leaving the VM permanently on the overlay)
is handled explicitly: the commit path verifies the device returned to the base
and fails loud otherwise, and the helpers are written so a re-run can detect and
finish an interrupted commit.

This module holds the pure protocol logic (argument construction, query-block
inspection, the commit state machine driven through an injected QMPClient) so it
is unit-testable without a real VM. The CLI (`cli.py`) wires it to the real
socket and rsync path contract.
"""

import logging
import os

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from clan_destiny.qemu_backup_hooks import qmp

logger = logging.getLogger("qemu_backup_hooks.snapshot")

# The graph node name we assign to the overlay. A fixed, recognisable name lets
# the commit/cleanup path find the overlay deterministically and lets a re-run
# detect an overlay left behind by an interrupted previous run.
OVERLAY_NODE_NAME = "clan-destiny-backup-overlay"


class SnapshotError(Exception):
    """A snapshot/commit operation could not be performed safely."""


@dataclass(frozen=True)
class DeviceImage:
    """The block device backing the VM disk and its current image chain."""

    # The `device` name (e.g. "virtio0") used as the block-commit target.
    device: str
    # Absolute path of the active (top) image file the guest writes to.
    active_file: str
    # Absolute path of the base image (the bottom of the chain), if known.
    base_file: str | None


def find_device_for_image(
    query_block_return: Any,
    base_image: str,
) -> DeviceImage:
    """Locate the block device whose image chain contains `base_image`.

    `query-block` returns one entry per device; each has an `inserted` object
    describing the active image (`file`) and a `backing_file_depth`/`image`
    chain. We match on the base image appearing anywhere in the chain so the
    lookup works both before a snapshot (base is active) and after one (base is
    the backing file under the overlay).

    Raises `SnapshotError` if no device matches — failing closed rather than
    guessing a device.
    """
    for device in qmp.iter_block_devices(query_block_return):
        name = device.get("device")
        inserted = device.get("inserted")
        if not isinstance(name, str) or not isinstance(inserted, dict):
            continue
        active_file = inserted.get("file")
        if not isinstance(active_file, str):
            continue
        chain_files = _image_chain_files(inserted)
        if base_image in chain_files or active_file == base_image:
            base = _chain_base(inserted)
            return DeviceImage(
                device=name,
                active_file=active_file,
                base_file=base,
            )
    raise SnapshotError(
        f"no QEMU block device is backed by {base_image}; is the VM running "
        "with the expected disk?"
    )


def _image_chain_files(inserted: dict[str, Any]) -> list[str]:
    """All `filename`/`file` paths in an `inserted.image` backing chain."""
    files: list[str] = []
    image: Any = inserted.get("image")
    while isinstance(image, dict):
        name = image.get("filename")
        if isinstance(name, str):
            files.append(name)
        image = image.get("backing-image")
    # `inserted.file` is the active layer path; include it for completeness.
    active = inserted.get("file")
    if isinstance(active, str) and active not in files:
        files.append(active)
    return files


def _chain_base(inserted: dict[str, Any]) -> str | None:
    """The bottom-most `filename` in the backing chain, if present."""
    base: str | None = None
    image: Any = inserted.get("image")
    while isinstance(image, dict):
        name = image.get("filename")
        if isinstance(name, str):
            base = name
        nxt = image.get("backing-image")
        if not isinstance(nxt, dict):
            break
        image = nxt
    return base


def overlay_is_active(device: DeviceImage, base_image: str) -> bool:
    """True when the device's active layer is NOT the base image — i.e. an
    overlay is currently inserted (a snapshot is in effect)."""
    return device.active_file != base_image


def create_overlay(
    client: qmp.QMPClient,
    *,
    base_image: str,
    overlay_file: str,
) -> DeviceImage:
    """Create a live external snapshot: an overlay backed by `base_image`.

    Returns the located `DeviceImage` (with the overlay now active). Fails
    closed if the device cannot be found, if an overlay is already active
    (a previous run did not clean up — refuse rather than stack overlays), or
    if QEMU rejects the snapshot.
    """
    device = find_device_for_image(client.execute("query-block"), base_image)
    if overlay_is_active(device, base_image):
        raise SnapshotError(
            f"device {device.device} already has an overlay active "
            f"({device.active_file}); refusing to create a second one. A "
            "previous backup likely did not complete its commit; investigate "
            "before retrying."
        )
    # The device is confirmed ON THE BASE here, so any pre-existing file at
    # `overlay_file` is orphaned debris from a previous run that died before
    # commit *after which QEMU was restarted onto the base* — NOT an overlay
    # the VM is currently using (that case is the refusal above). Only now is
    # it safe to remove it; blockdev-snapshot-sync would otherwise fail because
    # the overlay path already exists. We must NOT do this before the QMP
    # check: unlinking a live overlay orphans an in-use inode and loses every
    # post-snapshot guest write if QEMU later restarts.
    _remove_orphaned_overlay(overlay_file)
    try:
        client.execute(
            "blockdev-snapshot-sync",
            {
                "device": device.device,
                "snapshot-file": overlay_file,
                "snapshot-node-name": OVERLAY_NODE_NAME,
                "format": "qcow2",
            },
        )
    except qmp.QMPError as ex:
        raise SnapshotError(
            f"blockdev-snapshot-sync failed on {device.device}: {ex}"
        ) from ex
    # Re-read so the caller sees the overlay as the active layer.
    return find_device_for_image(client.execute("query-block"), base_image)


def _remove_orphaned_overlay(overlay_file: str) -> None:
    """Remove an orphaned overlay file, having already confirmed via QMP that
    the device is on the base. Fails closed: an unlink error (e.g. EACCES,
    EISDIR) aborts the snapshot rather than letting blockdev-snapshot-sync hit
    a pre-existing file."""
    try:
        os.unlink(overlay_file)
    except FileNotFoundError:
        return
    except OSError as ex:
        raise SnapshotError(
            f"cannot remove orphaned overlay file {overlay_file}: {ex}"
        ) from ex
    logger.warning("removed orphaned overlay file %s", overlay_file)


def commit_overlay(
    client: qmp.QMPClient,
    *,
    base_image: str,
    job_id: str = "clan-destiny-backup-commit",
    wait_event: Callable[[str], dict[str, Any]] | None = None,
) -> None:
    """Merge the active overlay back into `base_image` and remove the overlay.

    Runs the active-commit state machine: `block-commit` -> wait
    `BLOCK_JOB_READY` -> `block-job-complete` -> wait `BLOCK_JOB_COMPLETED`,
    then verifies the device is back on the base image. Any QMP error, a job
    completion carrying an `error`, or a device that did not return to the base
    raises `SnapshotError` so the caller can alarm on a dangling overlay.

    `wait_event` defaults to `client.wait_for_event`; it is injectable for
    tests.
    """
    wait = wait_event if wait_event is not None else client.wait_for_event
    device = find_device_for_image(client.execute("query-block"), base_image)
    if not overlay_is_active(device, base_image):
        # Nothing to commit: the device is already on the base. This is the
        # normal "no snapshot in effect" state; treat as a no-op success.
        logger.info(
            "device %s already on base %s; nothing to commit",
            device.device,
            base_image,
        )
        return

    try:
        client.execute(
            "block-commit",
            {"device": device.device, "job-id": job_id},
        )
    except qmp.QMPError as ex:
        raise SnapshotError(
            f"block-commit failed to start on {device.device}: {ex}"
        ) from ex

    # An active commit (the overlay is the guest's active layer) reaches READY
    # and waits for an explicit completion.
    ready = wait("BLOCK_JOB_READY")
    _check_job_event(ready, job_id, "BLOCK_JOB_READY")

    try:
        client.execute("block-job-complete", {"device": job_id})
    except qmp.QMPError as ex:
        raise SnapshotError(
            f"block-job-complete failed for {job_id}: {ex}"
        ) from ex

    completed = wait("BLOCK_JOB_COMPLETED")
    _check_job_completed(completed, job_id)

    # The device must now be back on the base; if not, the overlay is dangling.
    after = find_device_for_image(client.execute("query-block"), base_image)
    if overlay_is_active(after, base_image):
        raise SnapshotError(
            f"after commit, device {after.device} is still on "
            f"{after.active_file}, not the base {base_image}; the overlay is "
            "dangling and the VM must be inspected before the next backup."
        )


def _check_job_event(
    event: dict[str, Any],
    job_id: str,
    name: str,
) -> None:
    data = event.get("data", {})
    if not isinstance(data, dict) or data.get("device") != job_id:
        raise SnapshotError(f"received {name} for an unexpected job: {event!r}")


def _check_job_completed(event: dict[str, Any], job_id: str) -> None:
    _check_job_event(event, job_id, "BLOCK_JOB_COMPLETED")
    data = event.get("data", {})
    assert isinstance(data, dict)
    error = data.get("error")
    if error:
        raise SnapshotError(
            f"block-commit job {job_id} failed: {error}; the overlay was NOT "
            "merged and is dangling — inspect the VM."
        )
