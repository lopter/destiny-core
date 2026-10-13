# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import enum
import pydantic
import re
import urllib.parse
import warnings

from collections.abc import Mapping
from pathlib import Path
from pydantic_core import PydanticCustomError
from typing import Annotated, Any, override, Self


class BaseModel(pydantic.BaseModel):
    @staticmethod
    def _to_camel(snake: str) -> str:
        components = snake.split("_")
        return components[0] + "".join(
            word.capitalize() for word in components[1:]
        )

    model_config = pydantic.ConfigDict(
        alias_generator=_to_camel,
        populate_by_name=True,
        frozen=True,
        strict=True,
    )


class BackupType(enum.Enum):
    RESTIC_B2 = "restic-b2"
    RSYNC = "rsync"
    ZFS = "zfs"


class BackupDirection(enum.Enum):
    PUSH = "push"
    PULL = "pull"


class BackupAction(enum.Enum):
    # Defined here (not in job.py) so that rsync.py and job.py can both
    # import it without a job<->rsync import cycle (spec AR-1§2.3).
    DUMP = "dump"
    RESTORE = "restore"


class B2(BaseModel):
    bucket: str
    key_id_path: pydantic.FilePath
    application_key_path: pydantic.FilePath

    # Pre-computed values (set in model_post_init)
    key_id: str = pydantic.Field(default="", exclude=True)
    application_key: str = pydantic.Field(default="", exclude=True)

    @override
    def model_post_init(self, __context: Any) -> None:
        key_id = self.key_id_path.read_text().strip()
        object.__setattr__(self, "key_id", key_id)
        app_key = self.application_key_path.read_text().strip()
        object.__setattr__(self, "application_key", app_key)


def _validate_absolute_ok(path: str) -> bool:
    # The non-raising predicate the per-type job validator (AR-2§4.4) needs; the
    # raising AfterValidator below delegates to it so the two agree on what
    # "absolute" means.
    return path.startswith("/")


def _validate_absolute(path: str) -> str:
    if not _validate_absolute_ok(path):
        raise ValueError(f"path must be absolute, got: {path}")
    return path


AbsolutePath = Annotated[str, pydantic.AfterValidator(_validate_absolute)]


# A ZFS dataset name `pool[/child...]`: leading alnum, the charset the agent's
# short-name rule (AR-2§3.4) allows extended with `/` for the hierarchy, no leading
# '/', no '@'/'#', no whitespace. `fullmatch` (not `match`): `$` matches before a
# trailing newline, so `re.match` would accept "pool/foo\n" (AR-2§4.2).
_DATASET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*(/[A-Za-z0-9_.:\-]+)*")


def _is_dataset_name(name: str) -> bool:
    return (
        bool(_DATASET_RE.fullmatch(name))
        and "@" not in name
        and "#" not in name
    )


# The tool's sync-snapshot prefix (AR-2§2.2, AR-2§4.6): leading alnum, a body of
# `alnum . _ -`, and a single required trailing `:` (the field delimiter).
# Deliberately stricter than ZFS's `valid_char` (no space, no `%`, no embedded
# `:` so the `<prefix><fqdn>:<ts>` name stays three clean `:`-fields).
_SYNC_SNAP_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]*:")
_SYNC_SNAP_PREFIX_MAX_LEN = 32


def _validate_sync_snap_prefix(value: str) -> str:
    if not _SYNC_SNAP_PREFIX_RE.fullmatch(value):
        raise ValueError(
            f"sync_snap_prefix must be leading-alnum, [A-Za-z0-9._-]*, and end "
            f"in a single ':', got: {value!r}"
        )
    if len(value) > _SYNC_SNAP_PREFIX_MAX_LEN:
        # Cap so `pool/dataset@<prefix><fqdn>:<ts>` stays within ZFS's 255-byte
        # name limit (ZFS_MAX_DATASET_NAME_LEN).
        raise ValueError(
            f"sync_snap_prefix is too long (>{_SYNC_SNAP_PREFIX_MAX_LEN}): "
            f"{value!r}"
        )
    return value


SyncSnapPrefix = Annotated[
    str, pydantic.AfterValidator(_validate_sync_snap_prefix)
]


class OpenBao(BaseModel):
    addr: str
    role_id_path: pydantic.FilePath
    secret_id_path: pydantic.FilePath
    auth_approle_path: str = "approle"
    tls_cacert: pydantic.FilePath | None = pydantic.Field(
        default=None,
        alias="tlsCaCert",
    )
    tls_server_name: str | None = None
    engine_path: str
    signer_role: str

    # The on-disk path to the backups CA public key (the `ssh-public-key`
    # var of the clan-destiny-backups-ca generator, spec AR-1§1.4). It is an
    # AbsolutePath (not a FilePath) so config loading stays build-safe and
    # load-safe even where the file is absent.
    public_key_path: AbsolutePath

    @pydantic.model_validator(mode="after")
    def derive_tls_server_name(self) -> Self:
        if self.tls_server_name is None:
            parts = urllib.parse.urlparse(self.addr)
            if parts.hostname is None:
                msg = (
                    f"tls_server_name not specified and cannot be derived "
                    f"from addr: {self.addr}"
                )
                raise ValueError(msg)
            object.__setattr__(self, "tls_server_name", parts.hostname)
        return self


class SSH(BaseModel):
    ca: OpenBao
    public_key_path: pydantic.FilePath
    private_key_path: pydantic.FilePath

    # base64 ed25519 key body -> fqdn that owns it (spec AR-1§1.5). It maps a
    # presented certificate's embedded host key back to the caller's fqdn.
    known_hosts: dict[str, str] = pydantic.Field(default_factory=dict)

    @property
    def public_key(self) -> Path:
        return self.public_key_path

    @property
    def private_key(self) -> Path:
        return self.private_key_path


class Restic(BaseModel):
    cache_dir: pydantic.DirectoryPath
    b2: B2


class ZfsRetention(BaseModel):
    """Grandfather-Father-Son retention for a `zfs` job (AR-2§4.3.1).

    A count of recent / daily / weekly / monthly / yearly snapshots to keep on
    the backup dataset after a successful dump. Count-based (no clock at prune
    time, AR-2§2.7); ported from restic's ExpirePolicy. `NonNegativeInt` rejects a
    negative count at decode with no hand-written validator. A `None`
    `zfs_retention` (the field default on the job) keeps every snapshot.
    """

    keep_last: pydantic.NonNegativeInt = 0  # keep the N most recent (createtxg)
    keep_daily: pydantic.NonNegativeInt = 0
    keep_weekly: pydantic.NonNegativeInt = 0
    keep_monthly: pydantic.NonNegativeInt = 0
    keep_yearly: pydantic.NonNegativeInt = 0


class ZfsSettings(BaseModel):
    """Fleet-wide ZFS settings that are not per-job (AR-2§4.6)."""

    # The prefix of the tool's own sync snapshots (AR-2§2.2). Global, not per-job,
    # because it is the tool's fleet identity: it scopes retention's prune
    # (AR-2§2.7), names what the client creates (AR-2§2.2), and is parsed for the drift
    # warning (AR-2§2.5.1) — all of which must agree fleet-wide.
    sync_snap_prefix: SyncSnapPrefix = "clan-destiny-backups:"


class BackupJob(BaseModel):
    type: BackupType
    direction: BackupDirection
    local_host: str
    # Absolute filesystem path for rsync/restic-b2 jobs, a ZFS dataset name for
    # zfs jobs (AR-2§4.2). The path-vs-dataset rule is enforced per type in the
    # validator below (so it is `str` here, not AbsolutePath).
    local_path: str
    remote_host: str | None = None
    remote_path: str | None = None
    # The SSH connection target, decoupled from the identity (see the
    # addendum spec-addendum-remote-endpoint.md). When None, the connection
    # dials `remote_host`; when set, ssh connects to this host instead while
    # `remote_host` stays the authenticated identity used by the request
    # marker / sshd-agent authz. Only meaningful for rsync jobs; ignored for
    # restic-b2.
    remote_endpoint: str | None = None
    one_file_system: bool = True
    password_path: pydantic.FilePath | None = None
    retention: str | None = None

    # zfs-only knobs (AR-2§4.3, AR-2§4.3.1). `zfs_raw_send` makes `zfs send` carry `-w`
    # so the backup target stores ciphertext and never needs the dataset key.
    # `zfs_retention` is the GFS policy; None keeps every snapshot. Both are
    # rejected on non-zfs jobs by the validator.
    zfs_raw_send: bool = False
    zfs_retention: ZfsRetention | None = None

    # Pre/post hooks (spec AR-1§1.3). Each is an absolute path to a program (a
    # Nix derivation output). AbsolutePath, not FilePath, so the path need
    # not exist in the build sandbox. Hooks are push-only (see below).
    pre_dump_command: AbsolutePath | None = None
    post_dump_command: AbsolutePath | None = None
    pre_restore_command: AbsolutePath | None = None
    post_restore_command: AbsolutePath | None = None

    @property
    def hooks(self) -> Mapping[str, AbsolutePath | None]:
        return {
            "pre_dump_command": self.pre_dump_command,
            "post_dump_command": self.post_dump_command,
            "pre_restore_command": self.pre_restore_command,
            "post_restore_command": self.post_restore_command,
        }

    @pydantic.model_validator(mode="after")
    def validate_job_requirements(self) -> Self:
        if not self.local_host:
            raise ValueError("local_host is required")

        if self.type == BackupType.RSYNC:
            if not self.remote_host:
                raise ValueError("remote_host is required for rsync jobs")
            if not self.remote_path:
                raise ValueError("remote_path is required for rsync jobs")
            if not _validate_absolute_ok(self.local_path) or not (
                _validate_absolute_ok(self.remote_path)
            ):
                raise ValueError("rsync local_path/remote_path must be absolute")
        elif self.type == BackupType.ZFS:
            if not self.remote_host:
                raise ValueError("remote_host is required for zfs jobs")
            if not self.remote_path:
                raise ValueError("remote_path is required for zfs jobs")
            if not _is_dataset_name(self.local_path) or not (
                _is_dataset_name(self.remote_path)
            ):
                raise ValueError(
                    "zfs local_path/remote_path must be dataset names"
                )
        elif self.type == BackupType.RESTIC_B2:
            if not self.retention:
                raise ValueError("retention is required for restic-b2 jobs")
            if self.direction != BackupDirection.PUSH:
                raise ValueError("restic-b2 jobs only support push direction")
            if not _validate_absolute_ok(self.local_path):
                raise ValueError("restic local_path must be absolute")
            # The password requirement is NOT intrinsic to the job: the B2
            # password is the owning host's per-machine secret, absent on
            # other hosts. jobsByName is fleet-wide, so a host that does not
            # own a B2 job still carries it in its config. The requirement is
            # therefore fqdn-gated in Config.validate_config_requirements
            # (which knows self.fqdn), not here. (AR-1§1.3/AR-1§1.6)

        # Retention fields are type-scoped (AR-2§4.4): the restic `retention`
        # duration string stays restic-b2-only; the GFS `zfs_retention` policy
        # and `zfs_raw_send` are zfs-only. Reject the cross-type misconfig early.
        if self.zfs_raw_send and self.type != BackupType.ZFS:
            raise ValueError("zfsRawSend is only valid for zfs jobs")
        if self.zfs_retention is not None and self.type != BackupType.ZFS:
            raise ValueError("zfsRetention is only valid for zfs jobs")
        if self.retention is not None and self.type != BackupType.RESTIC_B2:
            raise ValueError(
                "retention (the restic --keep-within string) is only valid for "
                "restic-b2 jobs; zfs jobs use zfsRetention"
            )

        # Hooks are push-only (spec AR-1§1.3): a hook runs on local_host, which
        # only holds the data on a push job.
        if self.direction != BackupDirection.PUSH and any(self.hooks.values()):
            raise ValueError("hooks are only supported on push jobs")

        return self


class Config(BaseModel):
    # Authoritative local fqdn, supplied by the NixOS module (spec AR-1§1.2).
    fqdn: str
    jobs_by_name: dict[str, BackupJob] = pydantic.Field(default_factory=dict)
    restic: Restic | None = None
    ssh: SSH | None = None
    # Fleet-wide ZFS settings (AR-2§4.6); a default so old configs still load.
    zfs: ZfsSettings = ZfsSettings()

    @pydantic.model_validator(mode="after")
    def validate_config_requirements(self) -> Self:
        # Require `restic` when any restic-b2 job is local; require `ssh` when
        # any rsync OR zfs job involves this host as client OR server (the AR-1§1.6
        # gap fix: a pure backup server runs sshd-agent and needs ssh config yet
        # owns no local job; zfs reuses the same ssh/OpenBao block, AR-2§4.4).
        restic_local = 0
        ssh_participates = 0
        # (remote_host, remote_path) must be unique across zfs jobs: two zfs
        # jobs sharing a backup dataset would interleave streams and corrupt it
        # (AR-2§2.3, AR-2§4.4). The rendered jobsByName lists every job of the
        # fleet, so this check sees them all and a colliding pair now fails on
        # every host rather than only on the shared receiver.
        seen_zfs_targets: set[tuple[str, str]] = set()
        for name, job in self.jobs_by_name.items():
            # Hooks are store paths and only the owning host defines them, so
            # only the owning host can check them. A `path_not_file`-shaped
            # error type keeps `--ignore-missing-paths` able to skip it at
            # build time, when the store path is not yet realized.
            if job.local_host == self.fqdn:
                for field, hook in job.hooks.items():
                    # A hook field is `AbsolutePath`, which is an
                    # `Annotated[str, ...]`, not a `Path`.
                    if hook is not None and not Path(hook).is_file():
                        raise PydanticCustomError(
                            "hook_not_file",
                            "job {job_name}: hook {field} is not a file: "
                            "{hook}; the package that provides it is not "
                            "installed on this host",
                            {"job_name": name, "field": field, "hook": hook},
                        )
            if job.type == BackupType.RESTIC_B2:
                if job.local_host == self.fqdn:
                    restic_local += 1
                    # The B2 password is this host's per-machine secret; only
                    # require it for jobs this host actually runs (AR-1§1.6).
                    if not job.password_path:
                        raise ValueError(
                            f"restic-b2 job {name} runs on this host but "
                            f"has no password file"
                        )
            elif job.type in (BackupType.RSYNC, BackupType.ZFS):
                if job.local_host == self.fqdn or job.remote_host == self.fqdn:
                    ssh_participates += 1
                if job.type == BackupType.ZFS:
                    # restore-pull is unsupported (AR-2§2.5.3); warn (not error —
                    # dump-pull is valid) so it surfaces in validate-config and
                    # the Nix checkPhase. The name is only available here.
                    if job.direction == BackupDirection.PULL:
                        warnings.warn(
                            f"zfs pull job '{name}': restore is unsupported "
                            f"(restore-pull); this job can back up but must be "
                            f"restored out-of-band",
                            UserWarning,
                            stacklevel=2,
                        )
                    assert job.remote_host is not None
                    assert job.remote_path is not None
                    key = (job.remote_host, job.remote_path)
                    if key in seen_zfs_targets:
                        raise ValueError(
                            f"zfs job '{name}': (remote_host, remote_path) "
                            f"{key} is already used by another zfs job; backup "
                            f"datasets must be unique"
                        )
                    seen_zfs_targets.add(key)

        if restic_local > 0 and self.restic is None:
            raise ValueError(
                f"{restic_local} restic-b2 job(s) configured but "
                f"restic config is missing"
            )
        if ssh_participates > 0 and self.ssh is None:
            raise ValueError(
                f"{ssh_participates} rsync/zfs job(s) involve this host but "
                f"ssh config is missing"
            )
        return self


def load(filename: Path) -> Config:
    # The fqdn now comes from the file itself (spec AR-1§1.2); no parameter.
    return Config.model_validate_json(filename.read_text())
