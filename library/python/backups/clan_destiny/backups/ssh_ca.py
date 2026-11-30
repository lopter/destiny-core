# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import contextlib
import tempfile

from collections.abc import Generator, Iterable
from pathlib import Path
from typing import Any

from clan_destiny import openbao
from clan_destiny.backups import config, utils

__all__ = (
    "Client",
    "Error",
)


#: Bound every OpenBao request so a black-holed/unreachable server cannot
#: hang the AppRole login (and thus the orchestrator) unbounded — the network
#: analogue of the SSH ConnectTimeout (AR-2§1.4). A per-job wall-clock timeout
#: (orchestrator AR-2§2.9) is the coarser backstop above this.
REQUEST_TIMEOUT_S = 30.0


class Client:
    def __init__(self, cfg: config.SSH):
        self._vault = openbao.Client(
            addr=cfg.ca.addr,
            token=None,
            tls_cacert=cfg.ca.tls_cacert,
            tls_server_name=cfg.ca.tls_server_name,
            timeout_s=REQUEST_TIMEOUT_S,
        )
        self._vault.approle_login(
            role_id_path=cfg.ca.role_id_path,
            secret_id_path=cfg.ca.secret_id_path,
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
    ) -> Generator[Path, None, None]:
        # The client no longer dictates the server command (spec AR-1§4.3): we
        # send NO critical_options, so the role's default force-command is
        # applied and `allowed_critical_options = "none"` rejects any
        # caller-supplied override (spec AR-1§6.3). The cert only needs to be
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
        # under /run (tmpfs); RAII deletes it on exit (spec AR-1§4.3).
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=utils.run_dir(),
            prefix="clan-destiny-backups",
            delete=True,
        ) as certificate:
            assert certificate.write(signed_key) == len(signed_key)
            certificate.flush()
            yield Path(certificate.name)


class Error(Exception):
    pass
