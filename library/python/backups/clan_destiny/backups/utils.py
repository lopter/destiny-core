# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import atexit
import asyncio
import contextlib
import enum
import json
import os
import shutil
import subprocess
import tempfile

from collections.abc import Generator, Iterable
from pathlib import Path
from typing import IO

# What subprocess.Popen accepts for stdin/stdout/stderr: a redirection constant
# (subprocess.PIPE/DEVNULL are ints), an open file object (a gzip-capture pipe or
# another process's pipe, AR-2§2.4), or None (inherit). One definition shared by
# abort.Aborter and channel.SshChannel so the redirection contract cannot drift.
Redirect = int | IO[bytes] | None


def run_dir() -> Path:
    # /run (tmpfs) in production: ephemeral secret material — issued certs (ssh_ca)
    # and ControlMaster sockets (channel) — must stay off persistent storage
    # (AR-2§4.3). CLAN_DESTINY_BACKUPS_RUNDIR overrides it ONLY so non-root tests can
    # target a writable dir; production never sets it and gets /run.
    return Path(os.environ.get("CLAN_DESTINY_BACKUPS_RUNDIR", "/run"))


class PathHealth(enum.Enum):
    """Whether a backup endpoint path is usable on the host that owns it.

    An endpoint must both exist and live on a mounted filesystem; the two
    failure modes are kept distinct so callers can report which one happened.
    A missing directory and an unmounted filesystem need different operator
    action, and `findmnt --target` collapses them both into a non-zero exit,
    so the existence check has to happen separately and first.
    """

    OK = "ok"
    MISSING = "missing"
    NOT_MOUNTED = "not_mounted"


async def check_path_health(filepath: Path) -> PathHealth:
    """Classify ``filepath`` as an endpoint local to *this* host.

    Returns ``MISSING`` if the path does not exist, ``NOT_MOUNTED`` if it
    exists but its filesystem is not mounted (so writing to it would land on
    the root filesystem under an unmounted mountpoint), and ``OK`` otherwise.

    Each host can only classify the path that is local to it: the sender
    checks ``local_path``, the receiver (sshd-agent) checks ``remote_path``.
    """
    if not os.path.exists(filepath):
        return PathHealth.MISSING
    if not await is_mounted(filepath):
        return PathHealth.NOT_MOUNTED
    return PathHealth.OK


def _is_ancestor_or_equal(target: str, path: str) -> bool:
    # A path-boundary-aware prefix test so `/stash` matches `/stash/x` but NOT
    # `/stashed` (AR-2§3.3): equal, the root, or a `/`-delimited ancestor.
    if target == path:
        return True
    if target == "/":
        return path.startswith("/")
    return path.startswith(target + "/")


def declared_mountpoints(
    fstab_targets: Iterable[str],
    zfs_mountpoints: Iterable[str],
) -> set[str]:
    """The set of paths that *should* host a filesystem (AR-2§3.3): fstab targets ∪
    ZFS dataset mountpoints, dropping the non-path `none`/`legacy`/`-` values ZFS
    reports for datasets with no mountpoint."""
    declared = set(fstab_targets)
    for mountpoint in zfs_mountpoints:
        if mountpoint and mountpoint not in ("none", "legacy", "-"):
            declared.add(mountpoint)
    return declared


def endpoint_is_mounted(
    path: str,
    *,
    fstab_targets: Iterable[str],
    zfs_mountpoints: Iterable[str],
    live_mount: str | None,
) -> bool:
    """The pure mount-detection policy (AR-2§3.3), fed the three enumerations so it
    is unit-testable without `findmnt` or a real pool.

    The endpoint is mounted iff the DEEPEST declared mountpoint at or above
    `path` equals the `live_mount` that actually backs it; a declared mountpoint
    sitting BETWEEN the path and the nearest live mount means its filesystem is
    absent and a write would leak onto the parent (the not-mounted case)."""
    declared = declared_mountpoints(fstab_targets, zfs_mountpoints)
    candidates = [t for t in declared if _is_ancestor_or_equal(t, path)]
    if not candidates:
        return False
    deepest = max(candidates, key=len)
    return deepest == live_mount


async def _findmnt_targets(*args: str) -> tuple[int, list[str], str]:
    cmd = ["findmnt", "--json", *args]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    out, err = await proc.communicate()
    rc = proc.returncode if proc.returncode is not None else -1
    out_s, err_s = out.decode(), err.decode()
    # `findmnt --target` exits non-zero with no error when the path is on no
    # mount it knows; `--fstab` failing is a real fault. The caller distinguishes
    # by inspecting the rc; here we only surface a stderr-bearing failure.
    if rc != 0 and err_s:
        raise subprocess.CalledProcessError(rc, cmd, out_s, err_s)
    if not out_s.strip():
        return rc, [], err_s
    entries = json.loads(out_s).get("filesystems", [])
    return rc, [entry["target"] for entry in entries], err_s


async def _zfs_mountpoints() -> list[str]:
    # Enumerate ZFS dataset mountpoints. Conditional on the `zfs` CLI being
    # present (the `useZfs` build flag, AR-2§5.4): a zfs-free host has no `zfs`
    # binary, so FileNotFoundError degrades to fstab-only (correct — it has no
    # ZFS mounts). A `zfs` that IS present but exits non-zero is a genuine
    # pool/transport fault and is a HARD error, never silently degraded.
    cmd = ["zfs", "list", "-H", "-o", "mountpoint"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except FileNotFoundError:
        return []
    out, err = await proc.communicate()
    rc = proc.returncode if proc.returncode is not None else -1
    if rc != 0:
        raise subprocess.CalledProcessError(rc, cmd, out.decode(), err.decode())
    return [line for line in out.decode().splitlines() if line]


async def is_mounted(filepath: Path) -> bool:
    """Returns True if the filesystem where ``filepath`` resides is mounted.

    ZFS-aware (AR-2§3.3): a backup endpoint's filesystem may be a ZFS dataset mounted
    via its `mountpoint` property, which never appears in `/etc/fstab`. So the
    declared-mountpoint set is the union of fstab targets and `zfs list`
    mountpoints, and the decision is the pure `endpoint_is_mounted` policy.
    """

    # XXX: this only works on Linux for now:

    filepath = Path(os.path.realpath(str(filepath)))
    if not filepath.is_dir():
        filepath = filepath.parent
    path = str(filepath)

    # Run the three enumerations concurrently (they are independent processes).
    (_, fstab_targets, _), (_, live_targets, _), zfs_mountpoints = (
        await asyncio.gather(
            _findmnt_targets("--fstab"),
            _findmnt_targets("--target", path),
            _zfs_mountpoints(),
        )
    )
    # `findmnt --target` reports the single live mount backing the path.
    live_mount = live_targets[0] if live_targets else None
    return endpoint_is_mounted(
        path,
        fstab_targets=fstab_targets,
        zfs_mountpoints=zfs_mountpoints,
        live_mount=live_mount,
    )


@contextlib.contextmanager
def make_tmp_dir(
    suffix: str = "",
    prefix: str = "tmp",
    dir: str | None = None,
) -> Generator[Path, None, None]:
    tmpdir = tempfile.mkdtemp(suffix, prefix, dir)

    def _cleanup() -> None:
        shutil.rmtree(tmpdir, ignore_errors=True)

    _ = atexit.register(_cleanup)
    yield Path(tmpdir)
    _cleanup()
