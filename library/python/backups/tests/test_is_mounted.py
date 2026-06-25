"""Tests for the ZFS-aware mount detection (spec §3.3, §7.3).

The decision (deepest declared mountpoint vs the live mount) is a pure function
over three enumerations — fstab targets, `zfs list` mountpoints, and the live
`findmnt --target` mount — so the policy is tested directly with synthetic sets,
no findmnt or pool needed. Two I/O tests pin the degradation contract: a missing
`zfs` CLI degrades to fstab-only; a present-but-failing `zfs` is a hard error.
"""

import asyncio
import subprocess

import pytest

from pathlib import Path

from clan_destiny.backups import utils

FSTAB = ["/", "/boot"]


@pytest.mark.parametrize(
    ("path", "zfs_mp", "live", "expected"),
    [
        # A ZFS dataset mountpoint absent from fstab but present in `zfs list`:
        # mounted when it IS the live mount.
        ("/stash/v/etke", ["/stash", "/stash/v/etke"], "/stash/v/etke", True),
        # ...and NOT mounted when the live mount is its parent (the dataset is
        # unmounted; a child path would leak onto /stash).
        ("/stash/v/etke", ["/stash", "/stash/v/etke"], "/stash", False),
        # Path-boundary: /stash must not match /stashed.
        ("/stashed/x", [], "/", True),
        ("/stashed/x", ["/stash"], "/", True),
        # Deepest declared wins over a shallower one.
        ("/a/b/c", ["/a", "/a/b"], "/a/b", True),
        ("/a/b/c", ["/a", "/a/b"], "/a", False),
        # A plain fstab mount with no ZFS in play.
        ("/boot/efi", [], "/boot", True),
        ("/boot/efi", [], "/", False),
    ],
    ids=[
        "zfs-mounted", "zfs-unmounted", "boundary-no-zfs", "boundary-with-zfs",
        "deepest-mounted", "deepest-unmounted", "fstab-mounted",
        "fstab-not-mounted",
    ],
)
def test_endpoint_is_mounted_policy(
    path: str, zfs_mp: list[str], live: str, expected: bool
) -> None:
    assert (
        utils.endpoint_is_mounted(
            path, fstab_targets=FSTAB, zfs_mountpoints=zfs_mp, live_mount=live
        )
        is expected
    )


def test_declared_mountpoints_drops_non_path_values() -> None:
    declared = utils.declared_mountpoints(
        ["/", "/boot"], ["none", "legacy", "-", "", "/stash"]
    )
    assert declared == {"/", "/boot", "/stash"}


def test_no_declared_ancestor_is_not_mounted() -> None:
    # Pathological: not even "/" declared -> conservative not-mounted.
    assert (
        utils.endpoint_is_mounted(
            "/x", fstab_targets=[], zfs_mountpoints=[], live_mount="/"
        )
        is False
    )


# --------------------------------------------------------------------------- #
# The degradation contract (§3.3): zfs absent -> fstab-only; zfs failing -> hard
# --------------------------------------------------------------------------- #


class _FakeProc:
    def __init__(self, rc: int, out: bytes = b"", err: bytes = b"") -> None:
        self.returncode = rc
        self._out = out
        self._err = err

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._out, self._err


def _fstab_json() -> bytes:
    return b'{"filesystems":[{"target":"/"}]}'


def test_missing_zfs_cli_degrades_to_fstab_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exec(*cmd: str, **kwargs: object) -> _FakeProc:
        if cmd[0] == "zfs":
            raise FileNotFoundError("no zfs")  # the zfs-free build (§5.4)
        return _FakeProc(0, _fstab_json())

    monkeypatch.setattr(utils.asyncio, "create_subprocess_exec", fake_exec)
    # Must NOT raise; resolves fstab-only (path "/data" is on "/", which is live).
    assert asyncio.run(utils.is_mounted(Path("/data"))) is True


def test_present_but_failing_zfs_is_a_hard_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exec(*cmd: str, **kwargs: object) -> _FakeProc:
        if cmd[0] == "zfs":
            return _FakeProc(1, b"", b"pool fault")  # present but failing
        return _FakeProc(0, _fstab_json())

    monkeypatch.setattr(utils.asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(subprocess.CalledProcessError):
        asyncio.run(utils.is_mounted(Path("/data")))
