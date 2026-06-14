"""CLI tests: the action guard, the fail-closed pre-dump (no stdout on error),
and the happy-path stdout contract. Collaborators (the QMP client and the
snapshot helpers) are stubbed with dobles so no VM is needed."""

from pathlib import Path

import pytest

from click.testing import CliRunner, Result

from clan_destiny.qemu_backup_hooks import cli as cli_mod
from clan_destiny.qemu_backup_hooks import snapshot


def _env(tmp_path: Path, action: str, **extra: str) -> dict[str, str]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "disk.raw").write_text("x")
    env = {
        "CLAN_DESTINY_BACKUPS_JOB": "qemu_etke_cc",
        "CLAN_DESTINY_BACKUPS_ACTION": action,
        "CLAN_DESTINY_BACKUPS_LOCAL_PATH": str(data),
        "CLAN_DESTINY_BACKUPS_TMP_DIR": str(tmp_path / "tmp"),
    }
    env.update(extra)
    return env


def _run(args: list[str], env: dict[str, str]) -> Result:
    return CliRunner().invoke(
        cli_mod.main, args, env=env, catch_exceptions=False
    )


def test_pre_dump_wrong_action_fails_closed(tmp_path: Path) -> None:
    # Invoked as pre-dump but the runner says action=restore -> refuse, and
    # print nothing on stdout.
    res = _run(["pre-dump"], _env(tmp_path, "restore"))
    assert res.exit_code == 1
    assert res.stdout == ""
    assert "restore" in res.stderr


def test_pre_dump_happy_path_prints_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    base = data / "disk.raw"

    class _FakeClient:
        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def execute(self, command: str, arguments: object = None) -> object:
            return {"running": True}

    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())
    monkeypatch.setattr(
        cli_mod.snapshot,
        "create_overlay",
        lambda *a, **k: snapshot.DeviceImage(
            device="virtio0", active_file="/ov.qcow2", base_file=str(base)
        ),
    )
    res = _run(
        ["--base-image", str(base), "pre-dump"],
        _env(tmp_path, "dump"),
    )
    assert res.exit_code == 0
    assert res.stdout.strip() == str(base.resolve())


def test_pre_dump_snapshot_error_prints_no_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    base = data / "disk.raw"

    class _FakeClient:
        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def execute(self, command: str, arguments: object = None) -> object:
            return {"running": True}

    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())

    def _boom(*a: object, **k: object) -> object:
        raise snapshot.SnapshotError("overlay already active")

    monkeypatch.setattr(cli_mod.snapshot, "create_overlay", _boom)
    res = _run(
        ["--base-image", str(base), "pre-dump"],
        _env(tmp_path, "dump"),
    )
    assert res.exit_code == 1
    assert res.stdout == ""  # fail closed: nothing on stdout
    assert "overlay already active" in res.stderr


def test_post_dump_commit_failure_is_loud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc: object) -> None:
            pass

    monkeypatch.setattr(cli_mod.qmp, "QMPClient", lambda *a, **k: _FakeClient())

    def _boom(*a: object, **k: object) -> object:
        raise snapshot.SnapshotError("commit failed")

    monkeypatch.setattr(cli_mod.snapshot, "commit_overlay", _boom)
    res = _run(
        ["post-dump"],
        _env(tmp_path, "dump", CLAN_DESTINY_BACKUPS_RUN_STATUS="ok"),
    )
    assert res.exit_code == 1
    assert "commit" in res.stderr
