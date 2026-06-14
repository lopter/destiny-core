"""Unit tests for the BackupJob hook lifecycle (spec §2.5). No bao/sshd.

Drives a minimal BackupJob subclass whose transfer is a stub, so the
normative hook ordering / pre-hook stdout path resolution + containment /
exit-code translation / post-hook RUN_STATUS logic is exercised directly.
"""

import os
import stat

import pytest

from pathlib import Path

from clan_destiny.backups import config
from clan_destiny.backups.job import BackupJob


class _StubJob(BackupJob):
    """A BackupJob whose transfer just records the path it was given."""

    def __init__(self, job: config.BackupJob) -> None:
        super().__init__("stub", config.BackupType.RSYNC, job)
        self.transferred: Path | None = None

    def _dump(self, local_path: Path) -> None:  # type: ignore[override]
        assert self._result is not None
        self.transferred = local_path
        self._result.run.returncode = 0

    _restore = _dump  # same stub for both actions


def _job(tmp_path: Path, **hooks: str) -> config.BackupJob:
    fields: dict[str, object] = {
        "type": config.BackupType.RSYNC,
        "direction": config.BackupDirection.PUSH,
        "local_host": "h",
        "local_path": str(tmp_path / "data"),
        "remote_host": "peer",
        "remote_path": "/backups/data",
        **hooks,
    }
    return config.BackupJob.model_validate(fields)


def _script(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_no_hooks_uses_configured_path(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    with _StubJob(_job(tmp_path)) as job:
        result = job.dump()
    assert result.return_code == 0
    assert job.transferred == data


def test_pre_hook_overrides_path_inside_tmp(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    # The pre-hook prints a path under $CLAN_DESTINY_BACKUPS_TMP_DIR; the
    # runner must transfer that path instead of the configured local_path.
    pre = _script(
        tmp_path,
        "pre.sh",
        'staged="$CLAN_DESTINY_BACKUPS_TMP_DIR/staged"\n'
        'mkdir -p "$staged"\n'
        'echo "$staged"',
    )
    with _StubJob(_job(tmp_path, pre_dump_command=pre)) as job:
        result = job.dump()
        tmp_dir = job._tmp_dir
        assert tmp_dir is not None
        assert job.transferred == tmp_dir / "staged"
    assert result.return_code == 0


def test_pre_hook_path_escape_is_rejected(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    # The pre-hook prints /etc — outside local_path and tmp_dir — which must
    # fail the job before any transfer happens.
    pre = _script(tmp_path, "pre.sh", "echo /etc")
    with _StubJob(_job(tmp_path, pre_dump_command=pre)) as job:
        result = job.dump()
        assert job.transferred is None  # transfer never ran
    assert result.return_code != 0


def test_failed_pre_hook_aborts(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    pre = _script(tmp_path, "pre.sh", "exit 3")
    with _StubJob(_job(tmp_path, pre_dump_command=pre)) as job:
        result = job.dump()
        assert job.transferred is None
    assert result.return_code == 3


def test_missing_pre_hook_translates_to_127(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    with _StubJob(_job(tmp_path, pre_dump_command="/nonexistent/hook")) as job:
        result = job.dump()
    assert result.return_code == 127


def test_non_executable_pre_hook_translates_to_126(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    hook = tmp_path / "pre.sh"
    hook.write_text("#!/bin/sh\necho hi\n")  # not chmod +x
    with _StubJob(_job(tmp_path, pre_dump_command=str(hook))) as job:
        result = job.dump()
    assert result.return_code == 126


def test_post_hook_sees_run_status_ok(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    marker = tmp_path / "status"
    post = _script(
        tmp_path,
        "post.sh",
        f'echo "$CLAN_DESTINY_BACKUPS_RUN_STATUS" > {marker}',
    )
    with _StubJob(_job(tmp_path, post_dump_command=post)) as job:
        result = job.dump()
    assert result.return_code == 0
    assert marker.read_text().strip() == "ok"


def test_failed_post_hook_fails_job(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    post = _script(tmp_path, "post.sh", "exit 5")
    with _StubJob(_job(tmp_path, post_dump_command=post)) as job:
        result = job.dump()
    assert result.return_code == 5


def test_single_use_raii(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    job = _StubJob(_job(tmp_path))
    with job:
        job.dump()
    # The instance is single-use: a second __enter__ raises.
    with pytest.raises(RuntimeError, match="already used"):
        with job:
            pass


def test_tmp_dir_removed_on_exit(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    job = _StubJob(_job(tmp_path))
    with job:
        tmp_dir = job._tmp_dir
        assert tmp_dir is not None and tmp_dir.is_dir()
    assert not os.path.exists(tmp_dir)
