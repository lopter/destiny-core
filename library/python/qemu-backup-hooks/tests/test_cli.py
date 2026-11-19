# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""CLI tests: the fail-closed pre-dump (no stdout on error), the pre-dump
overlay rollback on failure, the happy-path stdout contract, and the env-var
contract (click reads CLAN_DESTINY_BACKUPS_JOB / _RUN_STATUS via `envvar=`).
Collaborators (the QMP client and the snapshot helpers) are doubled with
dobles so no VM is needed."""

from pathlib import Path
from typing import Any

from click.testing import CliRunner, Result
from dobles import InstanceDouble, expect  # type: ignore[import-untyped]

from clan_destiny.qemu_backup_hooks import cli as cli_mod
from clan_destiny.qemu_backup_hooks import snapshot

QMP_SOCKET = "/unused.sock"


def _qmp_client(*, status_queries: int) -> object:
    """Expect one QMP session on the socket, and return its client.

    Args:
        status_queries: The number of `query-status` commands that the
            session gets. The answer is that the VM runs.
    """
    client = InstanceDouble("clan_destiny.qemu_backup_hooks.qmp.QMPClient")
    expect(cli_mod.qmp).QMPClient.with_args(QMP_SOCKET).and_return(
        client
    ).once()
    expect(client).__enter__.and_return(client).once()
    expect(client).__exit__.once()
    expect(client).execute.with_args("query-status").and_return(
        {"running": True}
    ).exactly(status_queries)
    return client


def _base_image(tmp_path: Path) -> str:
    return str(tmp_path / "data" / "disk.raw")


def _overlay_file(tmp_path: Path) -> str:
    """Return the default overlay of the base image."""
    return str(tmp_path / "data" / ".disk.raw.clan-destiny-backup-overlay")


def _create_overlay(tmp_path: Path, client: object) -> Any:
    """Expect a snapshot of the base image through `client`."""
    return expect(cli_mod.snapshot).create_overlay.with_args(
        client,
        base_image=_base_image(tmp_path),
        overlay_file=_overlay_file(tmp_path),
    )


def _commit_overlay(tmp_path: Path, client: object) -> Any:
    """Expect a commit of the overlay into the base image."""
    return expect(cli_mod.snapshot).commit_overlay.with_args(
        client, base_image=_base_image(tmp_path)
    )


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
    return ["--qmp-socket", QMP_SOCKET, "--base-image", _base_image(tmp_path)]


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


def test_pre_dump_happy_path_prints_base(tmp_path: Path) -> None:
    base = _base_image(tmp_path)
    client = _qmp_client(status_queries=1)
    _create_overlay(tmp_path, client).and_return(
        snapshot.DeviceImage(
            device="virtio0", active_file="/ov.qcow2", base_file=base
        )
    ).once()
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 0
    assert res.stdout.strip() == base


def test_pre_dump_missing_base_image_fails_closed(tmp_path: Path) -> None:
    # The base image does not exist -> refuse before any QMP work, no stdout.
    missing = tmp_path / "data" / "absent.raw"
    args = ["--qmp-socket", QMP_SOCKET, "--base-image", str(missing)]
    res = _run(args + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""
    assert "does not exist" in res.stderr


def test_pre_dump_snapshot_error_rolls_back_and_no_stdout(
    tmp_path: Path,
) -> None:
    # create_overlay fails (possibly after issuing the snapshot): the CLI must
    # roll back via commit_overlay, print nothing on stdout, and exit non-zero.
    client = _qmp_client(status_queries=1)
    _create_overlay(tmp_path, client).and_raise(
        snapshot.SnapshotError("snapshot half-done")
    ).once()
    # The overlay rollback.
    _commit_overlay(tmp_path, client).once()
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""  # fail closed: nothing on stdout
    assert "snapshot half-done" in res.stderr


def test_pre_dump_rollback_failure_is_loud(tmp_path: Path) -> None:
    # Both create AND the rollback commit fail: the worst case (dangling
    # overlay). The error message must call that out explicitly.
    client = _qmp_client(status_queries=1)
    _create_overlay(tmp_path, client).and_raise(
        snapshot.SnapshotError("create failed")
    ).once()
    _commit_overlay(tmp_path, client).and_raise(
        snapshot.SnapshotError("commit failed too")
    ).once()
    res = _run(_global_args(tmp_path) + ["pre-dump"], _env(tmp_path))
    assert res.exit_code == 1
    assert res.stdout == ""
    assert "dangling overlay" in res.stderr
    assert "create failed" in res.stderr


def test_post_dump_commit_failure_is_loud(tmp_path: Path) -> None:
    client = _qmp_client(status_queries=0)
    _commit_overlay(tmp_path, client).and_raise(
        snapshot.SnapshotError("commit failed")
    ).once()
    res = _run(
        _global_args(tmp_path) + ["post-dump"],
        _env(tmp_path, CLAN_DESTINY_BACKUPS_RUN_STATUS="ok"),
    )
    assert res.exit_code == 1
    assert "commit" in res.stderr


def test_post_dump_commits_and_removes_overlay(tmp_path: Path) -> None:
    # Happy path: commit succeeds and the overlay file is removed.
    env = _env(tmp_path, CLAN_DESTINY_BACKUPS_RUN_STATUS="failed")
    overlay = Path(_overlay_file(tmp_path))
    overlay.write_text("overlay")
    client = _qmp_client(status_queries=0)
    _commit_overlay(tmp_path, client).once()
    res = _run(_global_args(tmp_path) + ["post-dump"], env)
    assert res.exit_code == 0
    assert not overlay.exists()  # overlay removed after commit


def test_default_overlay_is_base_sibling_dotfile() -> None:
    got = cli_mod._default_overlay_for("/stash/volumes/x/disk.raw")
    assert got == ("/stash/volumes/x/.disk.raw.clan-destiny-backup-overlay")
