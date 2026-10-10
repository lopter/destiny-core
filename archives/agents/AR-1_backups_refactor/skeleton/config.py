# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for clan_destiny/backups/config.py (spec §1).

Only the deltas from the baseline (destiny-core 63f414d) are shown in full;
unchanged models (B2, Restic, BaseModel, BackupType, BackupDirection,
AbsolutePath, the OpenBao TLS validator) are elided with `...` and must be kept
as-is. This file fixes signatures and the validator logic, not formatting.
"""

import enum
import pydantic
import urllib.parse

from pathlib import Path
from typing import Annotated, Self


class BaseModel(pydantic.BaseModel):
    # UNCHANGED from config.py:10-21 (camelCase aliases, frozen, strict).
    ...


class BackupType(enum.Enum):
    RESTIC_B2 = "restic-b2"
    RSYNC = "rsync"


class BackupDirection(enum.Enum):
    PUSH = "push"
    PULL = "pull"


class BackupAction(enum.Enum):
    # Defined here (not in job.py) so rsync.py and job.py can both import it
    # without a job<->rsync import cycle (spec §2.3).
    DUMP = "dump"
    RESTORE = "restore"


# UNCHANGED: B2 (config.py:34-48).


class OpenBao(BaseModel):
    addr: str
    role_id_path: pydantic.FilePath
    secret_id_path: pydantic.FilePath
    auth_approle_path: str = "approle"
    tls_cacert: pydantic.FilePath | None = pydantic.Field(default=None, alias="tlsCaCert")
    tls_server_name: str | None = None
    engine_path: str
    signer_role: str

    # NEW (§1.4): path to the backups CA public key (ssh-public-key var of the
    # clan-destiny-backups-ca generator). AbsolutePath, not FilePath, so it is
    # build-safe and load-safe even where the file is absent.
    public_key_path: Annotated[str, pydantic.AfterValidator(lambda p: p)]  # AbsolutePath

    @pydantic.model_validator(mode="after")
    def derive_tls_server_name(self) -> Self:
        # UNCHANGED from config.py:64-75.
        ...


class SSH(BaseModel):
    ca: OpenBao
    public_key_path: pydantic.FilePath   # this host's ed25519 public key
    private_key_path: pydantic.FilePath  # this host's ed25519 private key

    # NEW (§1.5): base64 ed25519 key body -> fqdn that owns it.
    known_hosts: dict[str, str] = pydantic.Field(default_factory=dict)

    @property
    def public_key(self) -> Path:
        return self.public_key_path

    @property
    def private_key(self) -> Path:
        return self.private_key_path


# UNCHANGED: Restic (config.py:92-94), _validate_absolute + AbsolutePath
# (config.py:97-103). Reuse the real AbsolutePath alias for the new fields above
# and below instead of the inline lambda placeholder.


class BackupJob(BaseModel):
    type: BackupType
    direction: BackupDirection
    local_host: str
    local_path: "AbsolutePath"            # noqa: F821 - real alias from config.py
    remote_host: str | None = None
    remote_path: "AbsolutePath | None" = None
    one_file_system: bool = True
    password_path: pydantic.FilePath | None = None
    retention: str | None = None

    # NEW (§1.3): pre/post hooks, push-only.
    pre_dump_command: "AbsolutePath | None" = None      # noqa: F821
    post_dump_command: "AbsolutePath | None" = None     # noqa: F821
    pre_restore_command: "AbsolutePath | None" = None   # noqa: F821
    post_restore_command: "AbsolutePath | None" = None  # noqa: F821

    @pydantic.model_validator(mode="after")
    def validate_job_requirements(self) -> Self:
        if not self.local_host:
            raise ValueError("local_host is required")

        if self.type == BackupType.RSYNC:
            if not self.remote_host:
                raise ValueError("remote_host is required for rsync jobs")
            if not self.remote_path:
                raise ValueError("remote_path is required for rsync jobs")
        elif self.type == BackupType.RESTIC_B2:
            if not self.retention:
                raise ValueError("retention is required for restic-b2 jobs")
            if self.direction != BackupDirection.PUSH:
                raise ValueError("restic-b2 jobs only support push direction")
            if not self.password_path:
                raise ValueError("a password file is required for restic-b2 jobs")

        # NEW (§1.3): hooks are push-only.
        if self.direction != BackupDirection.PUSH and any(
            (
                self.pre_dump_command,
                self.post_dump_command,
                self.pre_restore_command,
                self.post_restore_command,
            )
        ):
            raise ValueError("hooks are only supported on push jobs")

        return self


# DELETED: class ValidationContext (config.py:138-140).


class Config(BaseModel):
    fqdn: str  # NEW (§1.2): authoritative local fqdn, supplied by the NixOS module.
    jobs_by_name: dict[str, BackupJob] = pydantic.Field(default_factory=dict)
    restic: "Restic | None" = None  # noqa: F821
    ssh: SSH | None = None

    @pydantic.model_validator(mode="after")
    def validate_config_requirements(self) -> Self:
        # NEW (§1.6): no ValidationContext, no info argument, uses self.fqdn,
        # and requires `ssh` for rsync servers as well as rsync clients.
        restic_local = 0
        rsync_participates = 0
        for job in self.jobs_by_name.values():
            if job.type == BackupType.RESTIC_B2:
                if job.local_host == self.fqdn:
                    restic_local += 1
            elif job.type == BackupType.RSYNC:
                if job.local_host == self.fqdn or job.remote_host == self.fqdn:
                    rsync_participates += 1

        if restic_local > 0 and self.restic is None:
            raise ValueError(
                f"{restic_local} restic-b2 job(s) configured but restic config is missing"
            )
        if rsync_participates > 0 and self.ssh is None:
            raise ValueError(
                f"{rsync_participates} rsync job(s) involve this host but ssh config is missing"
            )
        return self


def load(filename: Path) -> Config:
    # NEW (§1.2): no fqdn parameter; fqdn comes from the file.
    return Config.model_validate_json(filename.read_text())
