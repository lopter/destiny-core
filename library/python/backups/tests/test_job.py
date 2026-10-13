# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for `BackupJob.from_name_and_config` (spec AR-1§2.3).

The config lists every job of the FLEET, so a job name alone does not make a
job runnable on this host. This constructor is the only one there is, and
every caller is about to drive the job it returns, so it holds the locality
rule: an unknown name and a job another host owns both raise `ValueError` with
a reason. Two tables: the rejections, then the type dispatch that must keep
working for a job this host owns.

`SshBackupJob.__init__` builds an `ssh_ca.Client`, whose own constructor
performs the OpenBao AppRole login (ssh_ca.py:38), so the two SSH-transport
dispatch cases stub the constructor. The rejections never reach it: they are
raised before the type dispatch.
"""

import pytest

from dobles import expect, InstanceDouble  # type: ignore[import-untyped]
from pathlib import Path
from typing import NamedTuple

from clan_destiny.backups import config, ssh_ca
from clan_destiny.backups.job import (
    BackupJob,
    ResticB2BackupJob,
    RsyncBackupJob,
    ZfsBackupJob,
)

FQDN = "host.kalessin.fr"
PEER = "peer.kalessin.fr"
OTHER = "other.kalessin.fr"


class RejectCase(NamedTuple):
    job_name: str
    # Every fragment must appear in the message, so a case pins the whole
    # reason and not just the first clause of it.
    fragments: tuple[str, ...]


_REJECTED: dict[str, RejectCase] = {
    "unknown-name-lists-the-known-jobs": RejectCase(
        job_name="nope",
        fragments=(
            "unknown job nope",
            # Sorted, so the list reads the same on every host.
            "b2_local, rsync_local, rsync_theirs, zfs_local",
        ),
    ),
    "foreign-job-names-its-owner": RejectCase(
        job_name="rsync_theirs",
        fragments=(
            "job rsync_theirs runs on " + OTHER,
            "not on this host (" + FQDN + ")",
            # The reason must say what to do about it.
            "run the command on " + OTHER,
        ),
    ),
}


@pytest.mark.parametrize(
    "case", tuple(_REJECTED.values()), ids=tuple(_REJECTED)
)
def test_from_name_and_config_rejects(case: RejectCase, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with pytest.raises(ValueError) as excinfo:
        BackupJob.from_name_and_config(case.job_name, cfg)
    message = str(excinfo.value)
    for fragment in case.fragments:
        assert fragment in message


class DispatchCase(NamedTuple):
    job_name: str
    expected_class: type[BackupJob]
    expected_type: config.BackupType
    # Whether the subclass builds an ssh_ca.Client, which logs into OpenBao.
    needs_ssh_ca: bool


_DISPATCHED: dict[str, DispatchCase] = {
    "local-rsync": DispatchCase(
        job_name="rsync_local",
        expected_class=RsyncBackupJob,
        expected_type=config.BackupType.RSYNC,
        needs_ssh_ca=True,
    ),
    "local-zfs": DispatchCase(
        job_name="zfs_local",
        expected_class=ZfsBackupJob,
        expected_type=config.BackupType.ZFS,
        needs_ssh_ca=True,
    ),
    "local-restic-b2": DispatchCase(
        job_name="b2_local",
        expected_class=ResticB2BackupJob,
        expected_type=config.BackupType.RESTIC_B2,
        needs_ssh_ca=False,
    ),
}


@pytest.mark.parametrize(
    "case", tuple(_DISPATCHED.values()), ids=tuple(_DISPATCHED)
)
def test_from_name_and_config_dispatches_on_type(
    case: DispatchCase, tmp_path: Path
) -> None:
    if case.needs_ssh_ca:
        # Inside this branch the construction IS required: an SSH-transport
        # job that stopped building its cert client would still satisfy the
        # asserts below, and only the verified call count catches it. The
        # restic-b2 row sets up no double at all, so it still proves the
        # opposite -- that the dispatch does not reach `ssh_ca` for it.
        client = InstanceDouble("clan_destiny.backups.ssh_ca.Client")
        expect(ssh_ca).Client.and_return(client).once()
    job = BackupJob.from_name_and_config(case.job_name, _cfg(tmp_path))
    assert isinstance(job, case.expected_class)
    assert job.name == case.job_name
    assert job.type is case.expected_type


def test_from_name_and_config_reports_an_empty_config() -> None:
    # No job at all: the known-job list must still read as a sentence rather
    # than trail off after the colon.
    cfg = config.Config(fqdn=FQDN, jobs_by_name={})
    with pytest.raises(ValueError, match=r"this config lists: \(none\)"):
        BackupJob.from_name_and_config("nope", cfg)


# --------------------------------------------------------------------------- #
# Construction helpers. One config holds a local job of each of the three
# types plus a job this host does not own, so both tables above read from the
# same fleet-wide table a real host would carry.
# --------------------------------------------------------------------------- #


def _cfg(tmp_path: Path) -> config.Config:
    return config.Config(
        fqdn=FQDN,
        restic=_restic(tmp_path),
        ssh=_ssh(tmp_path),
        jobs_by_name={
            "rsync_local": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host=FQDN,
                local_path="/srv/data/",
                remote_host=PEER,
                remote_path="/backups/data/",
            ),
            "zfs_local": config.BackupJob(
                type=config.BackupType.ZFS,
                direction=config.BackupDirection.PUSH,
                local_host=FQDN,
                local_path="tank/source",
                remote_host=PEER,
                remote_path="tank/backup",
            ),
            "b2_local": config.BackupJob(
                type=config.BackupType.RESTIC_B2,
                direction=config.BackupDirection.PUSH,
                local_host=FQDN,
                local_path="/srv/db",
                retention="6m",
                password_path=_write(tmp_path / "pw", "secret"),
            ),
            "rsync_theirs": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host=OTHER,
                local_path="/srv/elsewhere/",
                remote_host=PEER,
                remote_path="/backups/elsewhere/",
            ),
        },
    )


def _restic(tmp_path: Path) -> config.Restic:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(exist_ok=True)
    return config.Restic(
        cache_dir=cache_dir,
        b2=config.B2(
            bucket="restic-test",
            key_id_path=_write(tmp_path / "b2-key-id", "key-id"),
            application_key_path=_write(tmp_path / "b2-app-key", "app-key"),
        ),
    )


def _ssh(tmp_path: Path) -> config.SSH:
    return config.SSH(
        ca=config.OpenBao(
            addr="https://vault.test:8200",
            role_id_path=_write(tmp_path / "role-id", "r"),
            secret_id_path=_write(tmp_path / "secret-id", "s"),
            engine_path="ssh-backups-ca",
            signer_role="sshd-agent",
            public_key_path="/abs/ca.pub",
        ),
        public_key_path=_write(tmp_path / "host.pub", "ssh-ed25519 AAAA h"),
        private_key_path=_write(tmp_path / "host", "priv"),
    )


def _write(path: Path, text: str) -> Path:
    # The FilePath fields must name a file that exists.
    path.write_text(text)
    return path
