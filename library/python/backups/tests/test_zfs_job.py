# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Client-side ZfsBackupJob tests (spec AR-2§7.2): the op-aware readiness preflight,
the restore-pull client refusal, and the pre-hook path-override rejection.

`ssh_ca.Client` is stubbed so constructing the job performs no OpenBao login; the
zfs readiness seams are stubbed so no `zfs` runs.
"""

import pytest

from dobles import expect  # type: ignore[import-untyped]
from pathlib import Path

from clan_destiny.backups import config, ssh_ca, zfs
from clan_destiny.backups import job as job_mod
from clan_destiny.backups.config import BackupAction, BackupDirection


def _ssh_config(tmp_path: Path) -> config.SSH:
    for name in ("role_id", "secret_id", "host", "host.pub"):
        (tmp_path / name).write_text("x")
    ca_pub = tmp_path / "ca.pub"
    ca_pub.write_text("ssh-ed25519 AAAA backups-ca")
    return config.SSH(
        ca=config.OpenBao(
            addr="https://vault.test:8200",
            role_id_path=tmp_path / "role_id",
            secret_id_path=tmp_path / "secret_id",
            engine_path="ssh-backups-ca",
            signer_role="sshd-agent",
            public_key_path=str(ca_pub),
        ),
        public_key_path=tmp_path / "host.pub",
        private_key_path=tmp_path / "host",
    )


def _zfs_job(
    tmp_path: Path, direction: BackupDirection
) -> job_mod.ZfsBackupJob:
    ssh_config = _ssh_config(tmp_path)
    # No OpenBao login: stub the cert client out of construction.
    expect(ssh_ca).Client.with_args(ssh_config).and_return(object()).once()
    job_cfg = config.BackupJob(
        type=config.BackupType.ZFS,
        direction=direction,
        local_host="me.test",
        local_path="tank/source",
        remote_host="peer.test",
        remote_path="tank/backup",
    )
    return job_mod.ZfsBackupJob(
        "j",
        job_cfg,
        ssh_config,
        fqdn="me.test",
        sync_snap_prefix="clan-destiny-backups:",
    )


# --------------------------------------------------------------------------- #
# Op-aware local readiness (AR-2§2.8): leaf for a sender-client, parent for a
# receiver-client (so a dump-pull / restore-push bootstrap is not blocked).
# --------------------------------------------------------------------------- #


# One readiness case selector fans out across the job's direction, the seam
# stubbing (which seam is consulted, with the other proven untouched) and the
# expected readiness verdict.
@pytest.fixture(params=("push-present", "pull-present", "push-missing"))
def ready_case(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def ready_job(tmp_path: Path, ready_case: str) -> job_mod.ZfsBackupJob:
    direction = (
        BackupDirection.PULL
        if ready_case == "pull-present"
        else BackupDirection.PUSH
    )
    return _zfs_job(tmp_path, direction)


@pytest.fixture
def arrange_readiness(ready_case: str) -> None:
    if ready_case == "push-present":
        # client is the SENDER -> the leaf source dataset itself must exist.
        expect(zfs).dataset_exists.with_args("tank/source").and_return(
            True
        ).once()
        expect(zfs).parent_exists.never()
    elif ready_case == "pull-present":
        # client is the RECEIVER -> only the parent must exist, so a bootstrap
        # (the leaf does not yet exist locally) is not blocked.
        expect(zfs).parent_exists.with_args("tank/source").and_return(
            True
        ).once()
        expect(zfs).dataset_exists.never()
    else:  # push-missing
        expect(zfs).dataset_exists.with_args("tank/source").and_return(
            False
        ).once()
        expect(zfs).parent_exists.never()


@pytest.fixture
def expected_ready(ready_case: str) -> bool:
    return ready_case != "push-missing"


def test_local_dataset_ready_consults_the_op_correct_seam(
    ready_job: job_mod.ZfsBackupJob,
    arrange_readiness: None,
    expected_ready: bool,
) -> None:
    assert ready_job.local_dataset_ready(BackupAction.DUMP) is expected_ready


# --------------------------------------------------------------------------- #
# restore-pull is refused client-side (AR-2§2.5.3) — no ops issued.
# --------------------------------------------------------------------------- #


def test_restore_pull_refused_client_side(tmp_path: Path) -> None:
    job = _zfs_job(tmp_path, BackupDirection.PULL)
    with job:
        result = job.restore()
    assert result.return_code != 0
    assert any(
        "restore is not supported for zfs pull jobs" in line
        for line in result.log
    )


def test_restore_push_is_not_refused_at_the_guard(tmp_path: Path) -> None:
    # A restore-PUSH job is served (AR-2§2.5.3); the early restore-pull guard must
    # NOT fire for it. We stop it before any transport by feeding _replicate a
    # mismatched path (the pre-hook-override guard, below), proving it got PAST
    # the restore-pull check.
    job = _zfs_job(tmp_path, BackupDirection.PUSH)
    with job:
        assert job._result is not None
        job._replicate(BackupAction.RESTORE, Path("tank/somewhere-else"))
        assert job._result.run.returncode == 1
        assert any(
            "pre-hook path override is not supported" in line
            for line in job._result.log
        )


# --------------------------------------------------------------------------- #
# A pre-hook stdout path override is rejected for zfs (AR-2§2.8).
# --------------------------------------------------------------------------- #


def test_prehook_path_override_rejected(tmp_path: Path) -> None:
    job = _zfs_job(tmp_path, BackupDirection.PUSH)
    with job:
        assert job._result is not None
        # local_path != the configured dataset -> rejected before any transport.
        job._replicate(BackupAction.DUMP, Path("tank/elsewhere"))
        assert job._result.run.returncode == 1
        assert any(
            "pre-hook path override is not supported for zfs jobs" in line
            for line in job._result.log
        )
