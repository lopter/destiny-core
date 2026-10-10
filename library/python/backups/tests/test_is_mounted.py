# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the ZFS-aware mount detection (spec AR-2§3.3, AR-2§7.3).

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
from typing import NamedTuple

from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.backups import utils

FSTAB = ["/", "/boot"]


class PolicyCase(NamedTuple):
    path: str
    zfs_mountpoints: list[str]
    live_mount: str
    expected: bool


_POLICY_CASES: dict[str, PolicyCase] = {
    # A ZFS dataset mountpoint absent from fstab but present in `zfs list` is
    # mounted when it IS the live mount...
    "zfs-mounted": PolicyCase(
        path="/stash/v/etke",
        zfs_mountpoints=["/stash", "/stash/v/etke"],
        live_mount="/stash/v/etke",
        expected=True,
    ),
    # ...and NOT mounted when the live mount is its parent (the dataset is
    # unmounted; a child path would otherwise leak onto /stash).
    "zfs-unmounted": PolicyCase(
        path="/stash/v/etke",
        zfs_mountpoints=["/stash", "/stash/v/etke"],
        live_mount="/stash",
        expected=False,
    ),
    # Path-boundary: /stash must not match /stashed.
    "boundary-no-zfs": PolicyCase(
        path="/stashed/x", zfs_mountpoints=[], live_mount="/", expected=True
    ),
    "boundary-with-zfs": PolicyCase(
        path="/stashed/x",
        zfs_mountpoints=["/stash"],
        live_mount="/",
        expected=True,
    ),
    # Deepest declared wins over a shallower one.
    "deepest-mounted": PolicyCase(
        path="/a/b/c",
        zfs_mountpoints=["/a", "/a/b"],
        live_mount="/a/b",
        expected=True,
    ),
    "deepest-unmounted": PolicyCase(
        path="/a/b/c",
        zfs_mountpoints=["/a", "/a/b"],
        live_mount="/a",
        expected=False,
    ),
    # A plain fstab mount with no ZFS in play.
    "fstab-mounted": PolicyCase(
        path="/boot/efi",
        zfs_mountpoints=[],
        live_mount="/boot",
        expected=True,
    ),
    "fstab-not-mounted": PolicyCase(
        path="/boot/efi", zfs_mountpoints=[], live_mount="/", expected=False
    ),
}


# A NamedTuple row unpacks positionally into the parametrized arguments, so the
# test keeps a bare-argument signature (no `case.` attribute access).
@pytest.mark.parametrize(
    "path, zfs_mountpoints, live_mount, expected",
    tuple(_POLICY_CASES.values()),
    ids=tuple(_POLICY_CASES),
)
def test_endpoint_is_mounted_policy(
    path: str,
    zfs_mountpoints: list[str],
    live_mount: str,
    expected: bool,
) -> None:
    assert (
        utils.endpoint_is_mounted(
            path,
            fstab_targets=FSTAB,
            zfs_mountpoints=zfs_mountpoints,
            live_mount=live_mount,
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
# The degradation contract (AR-2§3.3): zfs absent -> fstab-only; zfs failing -> hard
# The single doubled boundary is asyncio.create_subprocess_exec; the cases
# differ only in how the `zfs` invocation behaves (the `findmnt` invocations
# always return a one-mount fstab). is_mounted runs exactly one `zfs` and two
# `findmnt` subprocesses, so we `expect` those counts; dobles' pytest plugin
# verifies them and tears the partial double down — no monkeypatch fixture.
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


def _is_zfs(*argv: object, **kwargs: object) -> bool:
    return bool(argv) and argv[0] == "zfs"


def _is_findmnt(*argv: object, **kwargs: object) -> bool:
    return bool(argv) and argv[0] == "findmnt"


def test_missing_zfs_cli_degrades_to_fstab_only() -> None:
    # The zfs-free build (AR-2§5.4): no `zfs` binary -> FileNotFoundError, which
    # _zfs_mountpoints swallows, so is_mounted resolves fstab-only.
    expect(asyncio).create_subprocess_exec.with_args_validator(
        _is_zfs
    ).and_raise(FileNotFoundError("no zfs")).once()
    expect(asyncio).create_subprocess_exec.with_args_validator(
        _is_findmnt
    ).and_return(_FakeProc(0, _fstab_json())).twice()
    assert asyncio.run(utils.is_mounted(Path("/data"))) is True


def test_present_but_failing_zfs_is_a_hard_error() -> None:
    # A `zfs` that IS present but exits non-zero is a pool/transport fault and
    # must propagate, never silently degrade.
    expect(asyncio).create_subprocess_exec.with_args_validator(
        _is_zfs
    ).and_return(_FakeProc(1, b"", b"pool fault")).once()
    expect(asyncio).create_subprocess_exec.with_args_validator(
        _is_findmnt
    ).and_return(_FakeProc(0, _fstab_json())).twice()
    with pytest.raises(subprocess.CalledProcessError):
        asyncio.run(utils.is_mounted(Path("/data")))
