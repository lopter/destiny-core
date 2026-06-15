"""Unit tests for the config schema changes (spec §1, §7.5). Pure, no
doubles.

Covers: fqdn is required; hooks are push-only (§1.3); ssh is required
whenever the host is an rsync client OR server (§1.6); restic required for
local B2 jobs.
"""

import json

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


def test_remote_endpoint_defaults_none() -> None:
    job = _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr")
    assert job.remote_endpoint is None


def test_remote_endpoint_camel_case_roundtrip() -> None:
    # The NixOS module emits the camelCase key `remoteEndpoint`; the model
    # reads it via its alias. Use model_validate_json (the model is
    # strict=True, so JSON parsing — not dict validation — performs the
    # str->enum/Path coercion the module's JSON relies on).
    job = config.BackupJob.model_validate_json(
        json.dumps(
            {
                "type": "rsync",
                "direction": "push",
                "localHost": FQDN,
                "localPath": "/srv/data",
                "remoteHost": "peer.kalessin.fr",
                "remotePath": "/backups/data",
                "remoteEndpoint": "[2001:db8::1]",
            }
        )
    )
    assert job.remote_endpoint == "[2001:db8::1]"
    # model_dump_json defaults to field (snake_case) names, like the other
    # fields, and populate_by_name lets it round-trip straight back in.
    dumped = job.model_dump_json()
    assert '"remote_endpoint":"[2001:db8::1]"' in dumped
    assert (
        config.BackupJob.model_validate_json(dumped).remote_endpoint
        == "[2001:db8::1]"
    )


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


def _b2_job(
    *, local_host: str, password_path: Path | None = None
) -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RESTIC_B2,
        direction=config.BackupDirection.PUSH,
        local_host=local_host,
        local_path="/srv/db",
        retention="6m",
        password_path=password_path,
    )


def test_password_required_for_local_b2_job() -> None:
    # local_host == fqdn -> this host owns the B2 job -> a password file is
    # required (strict where it matters: the ashpool case).
    with pytest.raises(
        pydantic.ValidationError,
        match="runs on this host but has no password file",
    ):
        config.Config(
            fqdn=FQDN,
            restic=None,
            jobs_by_name={"b": _b2_job(local_host=FQDN)},
        )


def test_password_not_required_for_non_local_b2_job() -> None:
    # local_host != fqdn -> this host does not own the B2 job, and the B2
    # password is the owner's per-machine secret. The fleet-wide jobsByName
    # still carries it, but validation must pass here (the wintermute case
    # that carries ashpool's B2 jobs). No restic block needed either, since
    # no B2 job is local.
    cfg = config.Config(
        fqdn="wks-sfo-wintermute.kalessin.fr",
        restic=None,
        jobs_by_name={
            "certbot_on_b2": _b2_job(local_host="nsrv-sfo-ashpool.kalessin.fr")
        },
    )
    assert cfg.jobs_by_name["certbot_on_b2"].password_path is None
