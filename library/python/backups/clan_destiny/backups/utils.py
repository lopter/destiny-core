import atexit
import asyncio
import contextlib
import enum
import json
import os
import shutil
import subprocess
import tempfile

from collections.abc import Generator
from pathlib import Path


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


async def is_mounted(filepath: Path) -> bool:
    """Returns True if the filesystem where ``filepath`` resides is mounted."""

    # XXX: this only works on Linux for now:

    filepath = Path(os.path.realpath(str(filepath)))
    if not filepath.is_dir():
        filepath = filepath.parent

    fstab_cmd = ["findmnt", "--json", "--fstab"]
    fstab_proc_f = asyncio.create_subprocess_exec(
        *fstab_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    mtab_cmd = ["findmnt", "--json", "--target", str(filepath)]
    mtab_proc_f = asyncio.create_subprocess_exec(
        *mtab_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    fstab_proc = await fstab_proc_f
    mtab_proc = await mtab_proc_f
    fstab_out, fstab_err = (
        buf.decode() for buf in await fstab_proc.communicate()
    )
    mtab_out, mtab_err = (buf.decode() for buf in await mtab_proc.communicate())
    fstab_rc = await fstab_proc.wait()
    mtab_rc = await mtab_proc.wait()
    if fstab_rc != 0 or len(fstab_err):
        raise subprocess.CalledProcessError(
            fstab_rc, fstab_cmd, fstab_out, fstab_err
        )
    if mtab_rc or len(mtab_err):
        raise subprocess.CalledProcessError(
            mtab_rc, mtab_cmd, mtab_out, mtab_err
        )

    fstab_entries = json.loads(fstab_out)["filesystems"]
    mtab_entries = json.loads(mtab_out)["filesystems"]

    file_fs = ""
    for mntent in fstab_entries:
        target = mntent["target"]
        if str(filepath).startswith(target):
            if len(target) > len(file_fs):
                file_fs = target

    return file_fs in (mntent["target"] for mntent in mtab_entries)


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
