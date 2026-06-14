"""CLI for the etke-cc QEMU backup hooks (clan-destiny-backups, spec §2.5).

One multiplexed console script with four subcommands matching the four hook
slots, plus the shared options that locate the VM:

    clan-destiny-qemu-backup-hooks pre-dump      ...   (prints rsync source)
    clan-destiny-qemu-backup-hooks post-dump     ...   (commits the overlay)
    clan-destiny-qemu-backup-hooks pre-restore   ...
    clan-destiny-qemu-backup-hooks post-restore  ...

The job is an rsync PUSH (jellicent -> ashpool), so all four hook slots are
available. Only dump hooks do real QEMU work; restore hooks guard the VM so a
restore cannot overwrite a live disk and re-arm it afterwards.

Dump lifecycle (the running VM stays up the whole time):
  pre-dump   : `blockdev-snapshot-sync` to an overlay so writes divert off the
               base; print the base image path (under localPath) for rsync.
  rsync      : copies the now-quiescent base.
  post-dump  : `block-commit` the overlay back into the base regardless of the
               transfer's RUN_STATUS, and delete the overlay.

Restore lifecycle (restore reverses direction: ashpool -> jellicent):
  pre-restore : refuse unless the VM is stopped, so we never overwrite a disk
                in use; print the base image path as the restore destination.
  post-restore: a no-op hook that just logs (the operator starts the VM).

Everything fails closed: a missing socket, a stopped/running mismatch, or any
QMP error exits non-zero with a JSON error on stderr, and a pre-hook that
fails prints nothing on stdout so the backups runner aborts the transfer.
"""

import json
import logging
import os
import sys

from pathlib import Path
from typing import NoReturn

import click

from clan_destiny.qemu_backup_hooks import hookenv, qmp, snapshot

logger = logging.getLogger("qemu_backup_hooks.cli")

DEFAULT_QMP_SOCKET = "/run/qemu-etke-cc/qmp.sock"
DEFAULT_BASE_IMAGE = "/stash/volumes/qemu-etke-cc/disk.raw"
# The overlay lives next to the base but is a dotfile so an rsync of the base
# file alone never copies it; it is removed after the commit. (We print the
# base FILE as the rsync source, so only disk.raw is transferred anyway, but
# the dotfile name is defensive in case the source is ever widened.)
DEFAULT_OVERLAY = (
    "/stash/volumes/qemu-etke-cc/.clan-destiny-backup-overlay.qcow2"
)


def _die(message: str) -> NoReturn:
    """Emit a JSON error on stderr and exit non-zero (fail closed)."""
    sys.stderr.write(
        "clan-destiny-qemu-backup-hooks: "
        + json.dumps({"error": message}, separators=(",", ":"))
        + "\n"
    )
    raise SystemExit(1)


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
    default=DEFAULT_QMP_SOCKET,
    show_default=True,
    help="Path to the VM's QMP unix socket.",
)
@click.option(
    "--base-image",
    default=DEFAULT_BASE_IMAGE,
    show_default=True,
    help="Path to the VM's base raw disk image (the file rsync copies).",
)
@click.option(
    "--overlay-file",
    default=DEFAULT_OVERLAY,
    show_default=True,
    help="Path for the transient qcow2 overlay created during a dump.",
)
@click.pass_context
def main(
    ctx: click.Context,
    qmp_socket: str,
    base_image: str,
    overlay_file: str,
) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    ctx.obj = _Ctx(qmp_socket, base_image, overlay_file)


@main.command("pre-dump")
@click.pass_obj
def pre_dump(ctx: _Ctx) -> None:
    """Snapshot the live VM and print the base image path for rsync."""
    env = _load_env_or_die("dump")
    base = Path(ctx.base_image)
    # The path we are about to print must satisfy the runner's containment
    # rule (§2.5.1): the base image is under localPath, so this passes; we
    # check it here to fail loud locally if the config is ever inconsistent.
    try:
        source = hookenv.check_containment(
            base, local_path=env.local_path, tmp_dir=env.tmp_dir
        )
    except hookenv.HookEnvError as ex:
        _die(str(ex))

    _remove_stale_overlay(ctx.overlay_file)
    try:
        with qmp.QMPClient(ctx.qmp_socket) as client:
            if not _vm_is_running(client):
                _die(
                    "VM is not running; refusing to snapshot. If the VM is "
                    "intentionally down, back up the base image directly."
                )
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
        _die(str(ex))

    # Only on full success do we print the rsync source path on stdout.
    click.echo(str(source))


@main.command("post-dump")
@click.pass_obj
def post_dump(ctx: _Ctx) -> None:
    """Commit the overlay back into the base, regardless of transfer status."""
    env = _load_env_or_die("dump")
    logger.info(
        "post-dump for job %s: transfer status=%s",
        env.job,
        env.run_status,
    )
    try:
        with qmp.QMPClient(ctx.qmp_socket) as client:
            snapshot.commit_overlay(client, base_image=ctx.base_image)
    except (qmp.QMPError, snapshot.SnapshotError) as ex:
        # A failed commit leaves the VM on the overlay: this is the dangerous
        # case. Fail loud so the post-hook failure surfaces in the backup
        # status email; do NOT delete the overlay (it still holds live writes).
        _die(f"failed to commit/remove the backup overlay: {ex}")

    _remove_overlay_file(ctx.overlay_file)
    logger.info("overlay committed and removed for job %s", env.job)


@main.command("pre-restore")
@click.pass_obj
def pre_restore(ctx: _Ctx) -> None:
    """Guard the VM is stopped, then print the base image restore target."""
    env = _load_env_or_die("restore")
    base = Path(ctx.base_image)
    try:
        target = hookenv.check_containment(
            base, local_path=env.local_path, tmp_dir=env.tmp_dir
        )
    except hookenv.HookEnvError as ex:
        _die(str(ex))

    # Restoring into a live disk would corrupt it. If the QMP socket exists and
    # the VM is running, refuse. If the socket is absent, the VM is down (its
    # unit is stopped), which is exactly what we require.
    if os.path.exists(ctx.qmp_socket):
        try:
            with qmp.QMPClient(ctx.qmp_socket) as client:
                if _vm_is_running(client):
                    _die(
                        "VM is running; stop qemu-etke-cc.service before "
                        "restoring so the restore does not corrupt a live disk."
                    )
        except qmp.QMPError as ex:
            _die(f"could not verify the VM is stopped: {ex}")

    click.echo(str(target))


@main.command("post-restore")
@click.pass_obj
def post_restore(ctx: _Ctx) -> None:
    """Log the restore outcome; the operator starts the VM manually."""
    env = _load_env_or_die("restore")
    logger.info(
        "post-restore for job %s: transfer status=%s; the VM was left stopped "
        "— start qemu-etke-cc.service to boot the restored disk",
        env.job,
        env.run_status,
    )


# ---- helpers ------------------------------------------------------------


def _load_env_or_die(expected_action: str) -> hookenv.HookEnv:
    try:
        env = hookenv.load()
    except hookenv.HookEnvError as ex:
        _die(str(ex))
    if env.action != expected_action:
        _die(
            f"hook invoked for action {env.action!r} but this is a "
            f"{expected_action!r} hook"
        )
    return env


def _remove_stale_overlay(overlay_file: str) -> None:
    """Remove an overlay file left behind by an interrupted previous run.

    `create_overlay` independently refuses to stack overlays (it checks the
    live device), so removing a stale *file* here only clears disk debris from
    a run that died before QEMU ever opened it; it never touches an overlay the
    VM is actively using (that path is guarded by create_overlay).
    """
    try:
        os.unlink(overlay_file)
        logger.warning("removed stale overlay file %s", overlay_file)
    except FileNotFoundError:
        pass
    except OSError as ex:
        _die(f"cannot remove stale overlay {overlay_file}: {ex}")


def _remove_overlay_file(overlay_file: str) -> None:
    try:
        os.unlink(overlay_file)
    except FileNotFoundError:
        pass
    except OSError as ex:
        logger.warning("could not remove overlay file %s: %s", overlay_file, ex)
