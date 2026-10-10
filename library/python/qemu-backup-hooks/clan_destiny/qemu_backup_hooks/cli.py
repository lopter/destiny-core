# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""clan-destiny-backups hooks to back up a live QEMU VM disk (spec AR-1§2.5).

A generic, deployment-agnostic tool: the VM is located entirely by CLI flags
(`--qmp-socket`, `--base-image`, `--overlay-file`), so any deployment can wrap
it. The VM-specific paths are injected by the wrapper whose absolute path goes
in a job's preDumpCommand/postDumpCommand/etc.

One multiplexed console script with four subcommands matching the four hook
slots:

    clan-destiny-qemu-backup-hooks pre-dump      ...   (prints rsync source)
    clan-destiny-qemu-backup-hooks post-dump     ...   (commits the overlay)
    clan-destiny-qemu-backup-hooks pre-restore   ...
    clan-destiny-qemu-backup-hooks post-restore  ...

Hooks are push-only (the runner only runs them on push jobs), so all four
slots are available. Only the dump hooks do real QEMU work; the restore hooks
guard the VM so a restore cannot overwrite a live disk.

Dump lifecycle (the running VM stays up the whole time):
  pre-dump   : `blockdev-snapshot-sync` to an overlay so writes divert off the
               base; print the base image path (under localPath) for rsync. On
               any failure it rolls back its own overlay (the runner will NOT
               run post-dump if pre-dump fails).
  rsync      : copies the now-quiescent base.
  post-dump  : `block-commit` the overlay back into the base regardless of the
               transfer's RUN_STATUS, verify the base is the active layer
               again, and delete the overlay.

Restore lifecycle (restore reverses direction):
  pre-restore : refuse unless the VM is stopped, so we never overwrite a disk
                in use; print the base image path as the restore destination.
  post-restore: a no-op hook that just logs (the operator starts the VM).

Everything fails closed: a missing socket, a stopped/running mismatch, or any
QMP error exits non-zero with a prefixed message on stderr (`HookError`), and a
pre-hook that fails prints nothing on stdout so the backups runner aborts the
transfer.
"""

import logging
import os
import sys

from pathlib import Path

import click

from clan_destiny.qemu_backup_hooks import qmp, snapshot

# The clan-destiny-backups runner invokes a hook with these env vars (job.py
# `_hook_env`); click reads the ones each command needs straight from the
# environment via `envvar=`, so there is no separate env-parsing layer.
JOB_ENVVAR = "CLAN_DESTINY_BACKUPS_JOB"
RUN_STATUS_ENVVAR = "CLAN_DESTINY_BACKUPS_RUN_STATUS"

logger = logging.getLogger("qemu_backup_hooks.cli")


def _default_overlay_for(base_image: str) -> str:
    """A sibling dotfile of the base image, used when --overlay-file is unset.

    A dotfile next to the base means an rsync of the base FILE never copies it
    (and even a directory-wide rsync would skip a dotfile only by intent); it
    is created during a dump and removed after the commit.
    """
    base = Path(base_image)
    return str(base.with_name(f".{base.name}.clan-destiny-backup-overlay"))


class HookError(click.ClickException):
    """A hook failure. Prints `clan-destiny-qemu-backup-hooks: <message>` on
    stderr and exits non-zero (click handles that) — fail closed. The program
    name prefix tags the line in the backup status email, where the hook's
    stderr is captured alongside rsync/QMP output."""

    def format_message(self) -> str:
        return f"clan-destiny-qemu-backup-hooks: {self.message}"


def _vm_is_running(client: qmp.QMPClient) -> bool:
    status = client.execute("query-status")
    return bool(isinstance(status, dict) and status.get("running"))


class _Ctx:
    def __init__(
        self,
        qmp_socket: str,
        base_image: str,
        overlay_file: str,
    ) -> None:
        self.qmp_socket = qmp_socket
        self.base_image = base_image
        self.overlay_file = overlay_file


@click.group(help=__doc__)
@click.option(
    "--qmp-socket",
    required=True,
    help="Path to the VM's QMP unix socket.",
)
@click.option(
    "--base-image",
    required=True,
    help="Path to the VM's base disk image (the file rsync copies).",
)
@click.option(
    "--overlay-file",
    default=None,
    help=(
        "Path for the transient qcow2 overlay created during a dump "
        "(default: a dotfile sibling of --base-image)."
    ),
)
@click.pass_context
def main(
    ctx: click.Context,
    qmp_socket: str,
    base_image: str,
    overlay_file: str | None,
) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    if overlay_file is None:
        overlay_file = _default_overlay_for(base_image)
    ctx.obj = _Ctx(qmp_socket, base_image, overlay_file)


@main.command("pre-dump")
@click.option("--job", envvar=JOB_ENVVAR, required=True)
@click.pass_obj
def pre_dump(ctx: _Ctx, job: str) -> None:
    """Snapshot the live VM and print the base image path for rsync."""
    logger.info("pre-dump for job %s", job)
    base = Path(ctx.base_image)
    # We back up the base image in place: it lives under the job's localPath
    # (where it must, to satisfy the runner's path rule), and keeping it there
    # also avoids copying a large image across filesystems into TMP_DIR. The
    # runner is the authority on whether the printed path is acceptable; the
    # hook just sanity-checks that the base image actually exists before
    # snapshotting it.
    if not base.is_file():
        raise HookError(f"base image {base} does not exist or is not a file")

    # NB: a pre-existing overlay file is removed only inside create_overlay,
    # AFTER QMP confirms the device is on the base — never here. Unlinking it
    # before that check would orphan an in-use inode if a previous run left the
    # VM live on the overlay, losing every post-snapshot guest write on the
    # next QEMU restart.
    try:
        with qmp.QMPClient(ctx.qmp_socket) as client:
            if not _vm_is_running(client):
                raise HookError(
                    "VM is not running; refusing to snapshot. If the VM is "
                    "intentionally down, back up the base image directly."
                )
            _create_overlay_or_rollback(ctx, client)
    except (qmp.QMPError, snapshot.SnapshotError) as ex:
        raise HookError(str(ex)) from ex

    # Only on full success do we print the rsync source path on stdout.
    click.echo(str(base))


def _create_overlay_or_rollback(ctx: "_Ctx", client: qmp.QMPClient) -> None:
    """Create the overlay, and on ANY failure afterwards roll it back.

    The backups runner does NOT run the post-dump hook when the pre-dump hook
    exits non-zero (spec AR-1§2.5.1, core's job.py `_run`), so a half-created
    overlay would dangle forever — live guest writes silently diverting off
    the base. Therefore pre-dump must undo its own overlay on every failure
    path: if anything after the snapshot raises, commit the overlay back into
    the base (idempotent; a no-op if the snapshot never took) and remove the
    overlay file before propagating the error.
    """
    try:
        device = snapshot.create_overlay(
            client,
            base_image=ctx.base_image,
            overlay_file=ctx.overlay_file,
        )
        logger.info(
            "overlay %s active on %s; base %s is now quiescent",
            device.active_file,
            device.device,
            ctx.base_image,
        )
    except (qmp.QMPError, snapshot.SnapshotError) as ex:
        # create_overlay may fail either before issuing the snapshot (nothing
        # to roll back) or after (an overlay is now live). commit_overlay
        # no-ops when the device is already on the base, so calling it here is
        # safe in both cases and tears down a partial overlay.
        _rollback_overlay(ctx, client, reason=str(ex))
        raise


def _rollback_overlay(
    ctx: "_Ctx",
    client: qmp.QMPClient,
    *,
    reason: str,
) -> None:
    logger.error("pre-dump failed (%s); rolling back any overlay", reason)
    try:
        snapshot.commit_overlay(client, base_image=ctx.base_image)
    except (qmp.QMPError, snapshot.SnapshotError) as rollback_ex:
        # The rollback itself failed: an overlay is dangling and live writes
        # are diverting off the base. This is the worst case; surface it as
        # loudly as possible (it is layered on top of the original failure).
        raise HookError(
            "pre-dump failed and the overlay could NOT be rolled back "
            f"({rollback_ex}); the VM is running on a dangling overlay and "
            "must be inspected immediately. Original failure: " + reason
        ) from rollback_ex
    _remove_overlay_file(ctx.overlay_file)


@main.command("post-dump")
@click.option("--job", envvar=JOB_ENVVAR, required=True)
@click.option("--run-status", envvar=RUN_STATUS_ENVVAR, default=None)
@click.pass_obj
def post_dump(ctx: _Ctx, job: str, run_status: str | None) -> None:
    """Commit the overlay back into the base, regardless of transfer status."""
    logger.info("post-dump for job %s: transfer status=%s", job, run_status)
    try:
        with qmp.QMPClient(ctx.qmp_socket) as client:
            snapshot.commit_overlay(client, base_image=ctx.base_image)
    except (qmp.QMPError, snapshot.SnapshotError) as ex:
        # A failed commit leaves the VM on the overlay: this is the dangerous
        # case. Fail loud so the post-hook failure surfaces in the backup
        # status email; do NOT delete the overlay (it still holds live writes).
        raise HookError(
            f"failed to commit/remove the backup overlay: {ex}"
        ) from ex

    _remove_overlay_file(ctx.overlay_file)
    logger.info("overlay committed and removed for job %s", job)


@main.command("pre-restore")
@click.option("--job", envvar=JOB_ENVVAR, required=True)
@click.pass_obj
def pre_restore(ctx: _Ctx, job: str) -> None:
    """Guard the VM is stopped, then print the base image restore target."""
    logger.info("pre-restore for job %s", job)
    base = Path(ctx.base_image)
    # The restore target is the base image in place (under localPath). Unlike
    # dump, we do NOT require it to exist: a restore may be re-creating it on a
    # wiped disk. The real guard here is that the VM must be stopped.

    # Restoring into a live disk would corrupt it. If the QMP socket exists and
    # the VM is running, refuse. If the socket is absent, the VM is down (its
    # unit is stopped), which is exactly what we require.
    if os.path.exists(ctx.qmp_socket):
        try:
            with qmp.QMPClient(ctx.qmp_socket) as client:
                if _vm_is_running(client):
                    raise HookError(
                        "VM is running; stop the VM's service before "
                        "restoring so the restore does not corrupt a live disk."
                    )
        except qmp.QMPError as ex:
            raise HookError(f"could not verify the VM is stopped: {ex}") from ex

    click.echo(str(base))


@main.command("post-restore")
@click.option("--job", envvar=JOB_ENVVAR, required=True)
@click.option("--run-status", envvar=RUN_STATUS_ENVVAR, default=None)
@click.pass_obj
def post_restore(ctx: _Ctx, job: str, run_status: str | None) -> None:
    """Log the restore outcome; the operator starts the VM manually."""
    logger.info(
        "post-restore for job %s: transfer status=%s; the VM was left stopped "
        "— start the VM's service to boot the restored disk",
        job,
        run_status,
    )


# ---- helpers ------------------------------------------------------------


def _remove_overlay_file(overlay_file: str) -> None:
    try:
        os.unlink(overlay_file)
    except FileNotFoundError:
        pass
    except OSError as ex:
        logger.warning("could not remove overlay file %s: %s", overlay_file, ex)
