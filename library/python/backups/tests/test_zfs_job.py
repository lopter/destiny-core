"""Client-side ZfsBackupJob tests (spec §7.2): the op-aware readiness preflight,
the restore-pull client refusal, and the pre-hook path-override rejection.

`ssh_ca.Client` is stubbed so constructing the job performs no OpenBao login; the
zfs readiness seams are stubbed so no `zfs` runs.
"""

import dobles  # type: ignore[import-untyped]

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
    # No OpenBao login: stub the cert client out of construction.
    dobles.allow(ssh_ca).Client.and_return(object())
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
        _ssh_config(tmp_path),
        fqdn="me.test",
        sync_snap_prefix="clan-destiny-backups:",
    )


# --------------------------------------------------------------------------- #
# Op-aware local readiness (§2.8): leaf for a sender-client, parent for a
# receiver-client (so a dump-pull / restore-push bootstrap is not blocked).
# --------------------------------------------------------------------------- #


def test_local_ready_dump_push_checks_leaf(tmp_path: Path) -> None:
    job = _zfs_job(tmp_path, BackupDirection.PUSH)  # client is the SENDER
    dobles.expect(zfs).dataset_exists.with_args("tank/source").and_return(
        True
    ).once()
    dobles.expect(zfs).parent_exists.never()
    assert job.local_dataset_ready(BackupAction.DUMP) is True


def test_local_ready_dump_pull_checks_parent(tmp_path: Path) -> None:
    job = _zfs_job(tmp_path, BackupDirection.PULL)  # client is the RECEIVER
    dobles.expect(zfs).parent_exists.with_args("tank/source").and_return(
        True
    ).once()
    dobles.expect(zfs).dataset_exists.never()
    assert job.local_dataset_ready(BackupAction.DUMP) is True


def test_local_ready_dump_push_missing_source(tmp_path: Path) -> None:
    job = _zfs_job(tmp_path, BackupDirection.PUSH)
    dobles.allow(zfs).dataset_exists.and_return(False)
    assert job.local_dataset_ready(BackupAction.DUMP) is False


# --------------------------------------------------------------------------- #
# restore-pull is refused client-side (§2.5.3) — no ops issued.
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
    # A restore-PUSH job is served (§2.5.3); the early restore-pull guard must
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
# A pre-hook stdout path override is rejected for zfs (§2.8).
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
