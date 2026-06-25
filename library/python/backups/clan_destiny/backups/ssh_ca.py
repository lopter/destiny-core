import contextlib
import hvac  # type: ignore[import-untyped]
import os
import requests
import tempfile

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, override

from clan_destiny.backups import config

__all__ = (
    "Client",
    "Error",
)


# Where ephemeral certificate material is written. Defaults to /run (tmpfs):
# keeping secrets off persistent storage is the point of the placement noted
# in the design (spec §4.3). Overridable via CLAN_DESTINY_BACKUPS_RUNDIR only
# so the test suite can target a tmpfs it can write to as a non-root user;
# production never sets it and gets /run.
def _run_dir() -> str:
    return os.environ.get("CLAN_DESTINY_BACKUPS_RUNDIR", "/run")


class Client:
    def __init__(self, cfg: config.SSH):
        session = requests.Session()

        # Setup TLS with custom CA & SNI if configured:
        if cfg.ca.tls_server_name or cfg.ca.tls_cacert:
            adapter = TLSAdapter(cfg.ca.tls_server_name, cfg.ca.tls_cacert)
            session.mount("https://", adapter)

        # Bound every OpenBao request so a black-holed/unreachable server cannot
        # hang the AppRole login (and thus the orchestrator) unbounded — the
        # network analogue of the SSH ConnectTimeout (§1.4). A per-job wall-clock
        # timeout (orchestrator §2.9) is the coarser backstop above this.
        self._vault: hvac.Client = hvac.Client(
            url=cfg.ca.addr, session=session, timeout=30
        )
        self._vault.auth.approle.login(
            cfg.ca.role_id_path.read_text(),
            cfg.ca.secret_id_path.read_text(),
            mount_point=cfg.ca.auth_approle_path,
        )

        assert cfg.public_key is not None
        self._public_key: Path = cfg.public_key
        self._signer_role: str = cfg.ca.signer_role
        self._mount_point: str = cfg.ca.engine_path

    @contextlib.contextmanager
    def issue_cert(
        self,
        id: str,
        valid_principals: Iterable[str] = ("root",),
    ) -> Iterator[Path]:
        # The client no longer dictates the server command (spec §4.3): we
        # send NO critical_options, so the role's default force-command is
        # applied and `allowed_critical_options = "none"` rejects any
        # caller-supplied override (spec §6.3). The cert only needs to be
        # valid at connection time (the session continues past expiry), so a
        # short 1h ttl suffices (the role caps max_ttl at 24h).
        response: Any = self._vault.secrets.ssh.sign_ssh_key(
            self._signer_role,
            self._public_key.read_text(),
            ttl="1h",
            valid_principals=",".join(valid_principals),
            cert_type="user",
            key_id=id,
            mount_point=self._mount_point,
        )
        if not isinstance(response, dict):
            msg = (
                f"Could not issue certificate, sign_ssh_key failed with "
                f"{response.status_code} {response.reason}: {response.text}"
            )
            raise Error(msg)

        signed_key = response["data"]["signed_key"]
        # Keep the secret material off persistent storage: write the cert
        # under /run (tmpfs); RAII deletes it on exit (spec §4.3).
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=_run_dir(),
            prefix="clan-destiny-backups",
            delete=True,
        ) as certificate:
            assert certificate.write(signed_key) == len(signed_key)
            certificate.flush()
            yield Path(certificate.name)


class Error(Exception):
    pass


class TLSAdapter(requests.adapters.HTTPAdapter):
    def __init__(
        self,
        server_name: str | None,
        ca_certs: Path | None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        msg = "At least one of server_name or ca_certs must be set"
        assert ca_certs or server_name, msg

        self.server_name = server_name
        self.ca_certs = ca_certs
        super().__init__(*args, **kwargs)

    @override
    def cert_verify(
        self,
        conn: Any,
        url: Any,
        verify: Any,
        cert: Any,
    ) -> None:
        # The implementation from `requests.adapters.HTTPAdapter` overrides
        # ca_certs on the connection returned by the poolmanager for some
        # reason. It seems to only apply for a situation with a (client) cert.
        #
        # I don't quite understand how it even worked before.
        pass

    @override
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        if self.server_name:
            kwargs["server_hostname"] = self.server_name
        if self.ca_certs:
            kwargs["ca_certs"] = str(self.ca_certs)
        return super().init_poolmanager(*args, **kwargs)
