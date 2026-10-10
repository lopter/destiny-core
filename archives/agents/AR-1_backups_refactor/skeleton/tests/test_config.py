# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the config schema changes (spec §1, §7.5). Pure, no doubles.

Covers: fqdn is required; hooks are push-only (§1.3); ssh is required whenever
the host is an rsync client OR server (§1.6); restic required for local B2 jobs.
"""

import pydantic
import pytest

from clan_destiny.backups import config

FQDN = "host.kalessin.fr"


def _rsync_job(*, local_host: str, remote_host: str, direction=config.BackupDirection.PUSH,
               **hooks) -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RSYNC,
        direction=direction,
        local_host=local_host,
        local_path="/srv/data",
        remote_host=remote_host,
        remote_path="/backups/data",
        **hooks,
    )


def test_config_requires_fqdn():
    with pytest.raises(pydantic.ValidationError):
        config.Config(jobs_by_name={})  # type: ignore[call-arg]  # missing fqdn


def test_hooks_allowed_on_push():
    job = _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr",
                     pre_dump_command="/nix/store/x/bin/pre")
    assert job.pre_dump_command == "/nix/store/x/bin/pre"


def test_hooks_rejected_on_pull():
    with pytest.raises(pydantic.ValidationError, match="hooks are only supported on push"):
        _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr",
                   direction=config.BackupDirection.PULL,
                   post_restore_command="/nix/store/x/bin/post")


def test_ssh_required_when_host_is_rsync_client():
    # local_host == fqdn -> this host is the client -> ssh is required.
    with pytest.raises(pydantic.ValidationError, match="ssh config is missing"):
        config.Config(fqdn=FQDN, ssh=None,
                      jobs_by_name={"j": _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr")})


def test_ssh_required_when_host_is_rsync_server():
    # remote_host == fqdn -> this host is the server (runs sshd-agent) -> ssh
    # is required even though there is no LOCAL job (the §1.6 gap fix).
    with pytest.raises(pydantic.ValidationError, match="ssh config is missing"):
        config.Config(fqdn=FQDN, ssh=None,
                      jobs_by_name={"j": _rsync_job(local_host="peer.kalessin.fr", remote_host=FQDN)})


def test_ssh_not_required_when_host_uninvolved():
    # Neither client nor server for the only rsync job -> ssh may be None.
    cfg = config.Config(fqdn=FQDN, ssh=None,
                        jobs_by_name={"j": _rsync_job(local_host="a.kalessin.fr",
                                                      remote_host="b.kalessin.fr")})
    assert cfg.ssh is None


def test_restic_required_for_local_b2_job(tmp_path):
    pw = tmp_path / "pw"          # password_path is a pydantic.FilePath; it must exist.
    pw.write_text("secret")
    with pytest.raises(pydantic.ValidationError, match="restic config is missing"):
        config.Config(
            fqdn=FQDN, restic=None,
            jobs_by_name={"b": config.BackupJob(
                type=config.BackupType.RESTIC_B2, direction=config.BackupDirection.PUSH,
                local_host=FQDN, local_path="/srv/db", retention="6m",
                password_path=pw)},
        )
