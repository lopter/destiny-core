"""Unit tests for the hook-protocol env parsing and the §2.5.1 containment
check (mirrors clan_destiny.backups.job._resolve_local_path)."""

import pytest

from pathlib import Path

from clan_destiny.qemu_backup_hooks import hookenv


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    base = {
        "CLAN_DESTINY_BACKUPS_JOB": "qemu_etke_cc",
        "CLAN_DESTINY_BACKUPS_ACTION": "dump",
        "CLAN_DESTINY_BACKUPS_LOCAL_PATH": str(tmp_path / "data"),
        "CLAN_DESTINY_BACKUPS_TMP_DIR": str(tmp_path / "tmp"),
    }
    base.update(overrides)
    return base


def test_load_parses_required(tmp_path: Path) -> None:
    env = hookenv.load(_env(tmp_path))
    assert env.job == "qemu_etke_cc"
    assert env.action == "dump"
    assert env.run_status is None


def test_load_missing_var_raises(tmp_path: Path) -> None:
    bad = _env(tmp_path)
    del bad["CLAN_DESTINY_BACKUPS_JOB"]
    with pytest.raises(hookenv.HookEnvError, match="CLAN_DESTINY_BACKUPS_JOB"):
        hookenv.load(bad)


def test_load_reads_run_status(tmp_path: Path) -> None:
    env = hookenv.load(_env(tmp_path, CLAN_DESTINY_BACKUPS_RUN_STATUS="failed"))
    assert env.run_status == "failed"


def test_containment_accepts_path_under_local_path(tmp_path: Path) -> None:
    local = tmp_path / "data"
    local.mkdir()
    img = local / "disk.raw"
    img.write_text("x")
    resolved = hookenv.check_containment(
        img, local_path=local, tmp_dir=tmp_path / "tmp"
    )
    assert resolved == img.resolve()


def test_containment_accepts_path_under_tmp_dir(tmp_path: Path) -> None:
    local = tmp_path / "data"
    local.mkdir()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    staged = tmp / "staged"
    staged.write_text("x")
    resolved = hookenv.check_containment(staged, local_path=local, tmp_dir=tmp)
    assert resolved == staged.resolve()


def test_containment_rejects_outside_path(tmp_path: Path) -> None:
    local = tmp_path / "data"
    local.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    with pytest.raises(hookenv.HookEnvError, match="not under local_path"):
        hookenv.check_containment(
            outside, local_path=local, tmp_dir=tmp_path / "tmp"
        )


def test_containment_rejects_tmp_dir_itself(tmp_path: Path) -> None:
    local = tmp_path / "data"
    local.mkdir()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    # tmp_dir itself is not allowed (must be strictly inside), and it is not
    # under local_path, so this must be rejected.
    with pytest.raises(hookenv.HookEnvError):
        hookenv.check_containment(tmp, local_path=local, tmp_dir=tmp)


def test_containment_unresolvable_path_raises(tmp_path: Path) -> None:
    local = tmp_path / "data"
    local.mkdir()
    with pytest.raises(hookenv.HookEnvError, match="cannot resolve"):
        hookenv.check_containment(
            tmp_path / "nope", local_path=local, tmp_dir=tmp_path / "tmp"
        )
