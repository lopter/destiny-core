"""Unit tests for the hook-protocol env parsing."""

import pytest

from clan_destiny.qemu_backup_hooks import hookenv


def _env(**overrides: str) -> dict[str, str]:
    # The runner also sets LOCAL_PATH/TMP_DIR; the hook ignores them, but keep
    # them here so the env is realistic.
    base = {
        "CLAN_DESTINY_BACKUPS_JOB": "qemu_etke_cc",
        "CLAN_DESTINY_BACKUPS_ACTION": "dump",
        "CLAN_DESTINY_BACKUPS_LOCAL_PATH": "/stash/volumes/qemu-etke-cc",
        "CLAN_DESTINY_BACKUPS_TMP_DIR": "/tmp/backups-xyz",
    }
    base.update(overrides)
    return base


def test_load_parses_required() -> None:
    env = hookenv.load(_env())
    assert env.job == "qemu_etke_cc"
    assert env.action == "dump"
    assert env.run_status is None


def test_load_missing_var_raises() -> None:
    bad = _env()
    del bad["CLAN_DESTINY_BACKUPS_JOB"]
    with pytest.raises(hookenv.HookEnvError, match="CLAN_DESTINY_BACKUPS_JOB"):
        hookenv.load(bad)


def test_load_reads_run_status() -> None:
    env = hookenv.load(_env(CLAN_DESTINY_BACKUPS_RUN_STATUS="failed"))
    assert env.run_status == "failed"
