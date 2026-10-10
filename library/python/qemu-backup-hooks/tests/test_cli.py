# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""CLI tests: the fail-closed pre-dump (no stdout on error), the pre-dump
overlay rollback on failure, the happy-path stdout contract, and the env-var
contract (click reads CLAN_DESTINY_BACKUPS_JOB / _RUN_STATUS via `envvar=`).
Collaborators (the QMP client and the snapshot helpers) are stubbed with
monkeypatch so no VM is needed."""

from pathlib import Path

import pytest

from click.testing import CliRunner, Result

from clan_destiny.qemu_backup_hooks import cli as cli_mod
from clan_destiny.qemu_backup_hooks import snapshot


class _FakeClient:
    """A QMPClient stand-in that reports the VM as running."""

    def __enter__(self) -> "_FakeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def execute(self, command: str, arguments: object = None) -> object:
        return {"running": True}


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    # The runner sets these; click reads JOB (and RUN_STATUS for post-hooks)
    # via `envvar=`. data/disk.raw exists so pre-dump's is_file() check passes.
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "disk.raw").write_text("x")
    env = {"CLAN_DESTINY_BACKUPS_JOB": "qemu_etke_cc"}
    env.update(extra)
    return env


def _global_args(tmp_path: Path) -> list[str]:
    base = tmp_path / "data" / "disk.raw"
    return ["--qmp-socket", "/unused.sock", "--base-image", str(base)]


def _run(args: list[str], env: dict[str, str]) -> Result:
    return CliRunner().invoke(
        cli_mod.main, args, env=env, catch_exceptions=False
    )


def test_pre_dump_missing_job_env_fails(tmp_path: Path) -> None:
    # click enforces the env contract: CLAN_DESTINY_BACKUPS_JOB feeds the
    # required --job, so its absence is a usage error (no env-parsing layer).
    res = _run(_global_args(tmp_path) + ["pre-dump"], {})
    assert res.exit_code != 0
    assert "job" in res.stderr.lower()


def test_pre_dump_happy_path_prints_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = tmp_path / "data" / "disk.raw"
    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())
    monkeypatch.setattr(
        cli_mod.snapshot,
        "create_overlay",
        lambda *a, **k: snapshot.DeviceImage(
            device="virtio0", active_file="/ov.qcow2", base_file=str(base)
        ),
    )
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 0
    assert res.stdout.strip() == str(base)


def test_pre_dump_missing_base_image_fails_closed(tmp_path: Path) -> None:
    # The base image does not exist -> refuse before any QMP work, no stdout.
    missing = tmp_path / "data" / "absent.raw"
    args = ["--qmp-socket", "/unused.sock", "--base-image", str(missing)]
    res = _run(args + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""
    assert "does not exist" in res.stderr


def test_pre_dump_snapshot_error_rolls_back_and_no_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # create_overlay fails (possibly after issuing the snapshot): the CLI must
    # roll back via commit_overlay, print nothing on stdout, and exit non-zero.
    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())

    def _boom(*a: object, **k: object) -> object:
        raise snapshot.SnapshotError("snapshot half-done")

    rolled_back: list[bool] = []

    def _rollback(*a: object, **k: object) -> None:
        rolled_back.append(True)

    monkeypatch.setattr(cli_mod.snapshot, "create_overlay", _boom)
    monkeypatch.setattr(cli_mod.snapshot, "commit_overlay", _rollback)
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""  # fail closed: nothing on stdout
    assert rolled_back == [True]  # the overlay rollback was attempted
    assert "snapshot half-done" in res.stderr


def test_pre_dump_rollback_failure_is_loud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both create AND the rollback commit fail: the worst case (dangling
    # overlay). The error message must call that out explicitly.
    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())

    def _create_boom(*a: object, **k: object) -> object:
        raise snapshot.SnapshotError("create failed")

    def _commit_boom(*a: object, **k: object) -> None:
        raise snapshot.SnapshotError("commit failed too")

    monkeypatch.setattr(cli_mod.snapshot, "create_overlay", _create_boom)
    monkeypatch.setattr(cli_mod.snapshot, "commit_overlay", _commit_boom)
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""
    assert "dangling overlay" in res.stderr
    assert "create failed" in res.stderr


def test_post_dump_commit_failure_is_loud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())

    def _boom(*a: object, **k: object) -> object:
        raise snapshot.SnapshotError("commit failed")

    monkeypatch.setattr(cli_mod.snapshot, "commit_overlay", _boom)
    res = _run(
        _global_args(tmp_path) + ["post-dump"],
        _env(tmp_path, CLAN_DESTINY_BACKUPS_RUN_STATUS="ok"),
    )
    assert res.exit_code == 1
    assert "commit" in res.stderr


def test_post_dump_commits_and_removes_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Happy path: commit succeeds and the overlay file is removed.
    env = _env(tmp_path, CLAN_DESTINY_BACKUPS_RUN_STATUS="failed")
    overlay = tmp_path / "data" / ".disk.raw.clan-destiny-backup-overlay"
    overlay.write_text("overlay")
    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())
    monkeypatch.setattr(
        cli_mod.snapshot, "commit_overlay", lambda *a, **k: None
    )
    res = _run(_global_args(tmp_path) + ["post-dump"], env)
    assert res.exit_code == 0
    assert not overlay.exists()  # overlay removed after commit


def test_default_overlay_is_base_sibling_dotfile() -> None:
    got = cli_mod._default_overlay_for("/stash/volumes/x/disk.raw")
    assert got == ("/stash/volumes/x/.disk.raw.clan-destiny-backup-overlay")
