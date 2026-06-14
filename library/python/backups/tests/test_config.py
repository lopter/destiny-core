"""Unit tests for the config schema changes (spec §1, §7.5). Pure, no
doubles.

Covers: fqdn is required; hooks are push-only (§1.3); ssh is required
whenever the host is an rsync client OR server (§1.6); restic required for
local B2 jobs.
"""

import pydantic
import pytest

from pathlib import Path

from clan_destiny.backups import config

FQDN = "host.kalessin.fr"


def _rsync_job(
    *,
    local_host: str,
    remote_host: str,
    direction: config.BackupDirection = config.BackupDirection.PUSH,
    **hooks: str,
) -> config.BackupJob:
    fields: dict[str, object] = {
        "type": config.BackupType.RSYNC,
        "direction": direction,
        "local_host": local_host,
        "local_path": "/srv/data",
        "remote_host": remote_host,
        "remote_path": "/backups/data",
        **hooks,
    }
    return config.BackupJob.model_validate(fields)


def test_config_requires_fqdn() -> None:
    with pytest.raises(pydantic.ValidationError):
        config.Config(jobs_by_name={})  # type: ignore[call-arg]


def test_hooks_allowed_on_push() -> None:
    job = _rsync_job(
        local_host=FQDN,
        remote_host="peer.kalessin.fr",
        pre_dump_command="/nix/store/x/bin/pre",
    )
    assert job.pre_dump_command == "/nix/store/x/bin/pre"


def test_hooks_rejected_on_pull() -> None:
    with pytest.raises(
        pydantic.ValidationError, match="hooks are only supported on push"
    ):
        _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            direction=config.BackupDirection.PULL,
            post_restore_command="/nix/store/x/bin/post",
        )


def test_ssh_required_when_host_is_rsync_client() -> None:
    # local_host == fqdn -> this host is the client -> ssh is required.
    with pytest.raises(pydantic.ValidationError, match="ssh config is missing"):
        config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr")
            },
        )


def test_ssh_required_when_host_is_rsync_server() -> None:
    # remote_host == fqdn -> this host is the server (runs sshd-agent) -> ssh
    # is required even though there is no LOCAL job (the §1.6 gap fix).
    with pytest.raises(pydantic.ValidationError, match="ssh config is missing"):
        config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(local_host="peer.kalessin.fr", remote_host=FQDN)
            },
        )


def test_ssh_not_required_when_host_uninvolved() -> None:
    # Neither client nor server for the only rsync job -> ssh may be None.
    cfg = config.Config(
        fqdn=FQDN,
        ssh=None,
        jobs_by_name={
            "j": _rsync_job(
                local_host="a.kalessin.fr", remote_host="b.kalessin.fr"
            )
        },
    )
    assert cfg.ssh is None


def test_restic_required_for_local_b2_job(tmp_path: Path) -> None:
    pw = tmp_path / "pw"
    pw.write_text("secret")  # password_path is a FilePath; it must exist.
    with pytest.raises(
        pydantic.ValidationError, match="restic config is missing"
    ):
        config.Config(
            fqdn=FQDN,
            restic=None,
            jobs_by_name={
                "b": config.BackupJob(
                    type=config.BackupType.RESTIC_B2,
                    direction=config.BackupDirection.PUSH,
                    local_host=FQDN,
                    local_path="/srv/db",
                    retention="6m",
                    password_path=pw,
                )
            },
        )
