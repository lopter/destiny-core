import enum
import pydantic
import urllib.parse

from pathlib import Path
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


class BackupDirection(enum.Enum):
    PUSH = "push"
    PULL = "pull"


class BackupAction(enum.Enum):
    # Defined here (not in job.py) so that rsync.py and job.py can both
    # import it without a job<->rsync import cycle (spec §2.3).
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


def _validate_absolute(path: str) -> str:
    if not path.startswith("/"):
        raise ValueError(f"path must be absolute, got: {path}")
    return path


AbsolutePath = Annotated[str, pydantic.AfterValidator(_validate_absolute)]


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
    # var of the clan-destiny-backups-ca generator, spec §1.4). It is an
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

    # base64 ed25519 key body -> fqdn that owns it (spec §1.5). It maps a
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


class BackupJob(BaseModel):
    type: BackupType
    direction: BackupDirection
    local_host: str
    local_path: AbsolutePath
    remote_host: str | None = None
    remote_path: AbsolutePath | None = None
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

    # Pre/post hooks (spec §1.3). Each is an absolute path to a program (a
    # Nix derivation output). AbsolutePath, not FilePath, so the path need
    # not exist in the build sandbox. Hooks are push-only (see below).
    pre_dump_command: AbsolutePath | None = None
    post_dump_command: AbsolutePath | None = None
    pre_restore_command: AbsolutePath | None = None
    post_restore_command: AbsolutePath | None = None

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
            # The password requirement is NOT intrinsic to the job: the B2
            # password is the owning host's per-machine secret, absent on
            # other hosts. jobsByName is fleet-wide, so a host that does not
            # own a B2 job still carries it in its config. The requirement is
            # therefore fqdn-gated in Config.validate_config_requirements
            # (which knows self.fqdn), not here. (§1.3/§1.6)

        # Hooks are push-only (spec §1.3): a hook runs on local_host, which
        # only holds the data on a push job.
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


class Config(BaseModel):
    # Authoritative local fqdn, supplied by the NixOS module (spec §1.2).
    fqdn: str
    jobs_by_name: dict[str, BackupJob] = pydantic.Field(default_factory=dict)
    restic: Restic | None = None
    ssh: SSH | None = None

    @pydantic.model_validator(mode="after")
    def validate_config_requirements(self) -> Self:
        # Require `restic` when any restic-b2 job is local; require `ssh`
        # when any rsync job involves this host as client OR server (the
        # §1.6 gap fix: a pure backup server runs sshd-agent and needs ssh
        # config yet owns no local rsync job).
        restic_local = 0
        rsync_participates = 0
        for name, job in self.jobs_by_name.items():
            if job.type == BackupType.RESTIC_B2:
                if job.local_host == self.fqdn:
                    restic_local += 1
                    # The B2 password is this host's per-machine secret; only
                    # require it for jobs this host actually runs (§1.6).
                    if not job.password_path:
                        raise ValueError(
                            f"restic-b2 job {name} runs on this host but "
                            f"has no password file"
                        )
            elif job.type == BackupType.RSYNC:
                if job.local_host == self.fqdn or job.remote_host == self.fqdn:
                    rsync_participates += 1

        if restic_local > 0 and self.restic is None:
            raise ValueError(
                f"{restic_local} restic-b2 job(s) configured but "
                f"restic config is missing"
            )
        if rsync_participates > 0 and self.ssh is None:
            raise ValueError(
                f"{rsync_participates} rsync job(s) involve this host but "
                f"ssh config is missing"
            )
        return self


def load(filename: Path) -> Config:
    # The fqdn now comes from the file itself (spec §1.2); no parameter.
    return Config.model_validate_json(filename.read_text())
