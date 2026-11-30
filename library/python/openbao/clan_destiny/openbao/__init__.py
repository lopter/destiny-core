# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The OpenBao client that the clan-destiny programs share.

`Client` is an `hvac.Client` that uses the token it is given, or none, and
takes nothing from the environment or from the home directory of the
caller."""

import hvac
import hvac.exceptions
import os
import re
import requests
import requests.adapters

from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Self, override

__all__ = (
    "Client",
    "Error",
    "ServerNameAdapter",
    "is_transient",
)

#: The answers of the API that say that OpenBao failed by itself.
_SERVER_ERRORS = (
    hvac.exceptions.InternalServerError,
    hvac.exceptions.VaultNotInitialized,
    hvac.exceptions.BadGateway,
    hvac.exceptions.VaultDown,
)


# hvac has no types, thus its client is `Any` for mypy.
class Client(hvac.Client):  # type: ignore[misc]
    """A client for the OpenBao at `addr`, which sends `token`, or no token
    for a login.

    `tls_cacert` is the CA that signed the certificate of OpenBao; without
    it, the certificate can come from every public CA. `tls_server_name` is
    the name in the certificate of OpenBao, when the host of `addr` is not
    that name."""

    #: What `bao` uses when `BAO_CLIENT_TIMEOUT` is not set.
    DEFAULT_TIMEOUT_S = 60.0

    _TIMEOUT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m|h)?")
    _SECONDS_IN: ClassVar[Mapping[str | None, float]] = {
        None: 1.0,
        "ms": 0.001,
        "s": 1.0,
        "m": 60.0,
        "h": 3600.0,
    }

    def __init__(
        self,
        addr: str,
        token: str | None,
        tls_cacert: Path | None,
        tls_server_name: str | None,
        timeout_s: float,
    ) -> None:
        session = requests.Session()
        # Without this, requests reads the proxy variables, the CA bundle
        # variables and `~/.netrc`.
        session.trust_env = False
        # hvac replaces its own `verify` argument with the one of the
        # session. With a path, the server must have a certificate of that
        # CA; `True` accepts every public CA.
        if tls_cacert is not None:
            session.verify = str(tls_cacert)
        if tls_server_name is not None:
            adapter = ServerNameAdapter(server_name=tls_server_name)
            session.mount(prefix="https://", adapter=adapter)
        # hvac reads each argument that is None from the environment: the
        # token from `VAULT_TOKEN` or `~/.vault-token`, the client
        # certificate from `VAULT_CLIENT_CERT`.
        hvac.Client.__init__(
            self,
            url=addr,
            token="" if token is None else token,
            cert=(),
            timeout=timeout_s,
            session=session,
        )

    @classmethod
    def from_environment(
        cls,
        token: str | None,
        environ: Mapping[str, str] = os.environ,
    ) -> Self:
        """Read the four variables that `bao` reads for the address, the
        TLS values and the timeout in `environ`. The token is not one of
        them."""
        if not (addr := environ.get("BAO_ADDR")):
            raise Error(
                "BAO_ADDR is not set; it gives the URL of OpenBao, for "
                "example https://openbao.example:8200"
            )
        tls_cacert = environ.get("BAO_CACERT")
        timeout_s = cls.DEFAULT_TIMEOUT_S
        if timeout := environ.get("BAO_CLIENT_TIMEOUT"):
            match = cls._TIMEOUT_RE.fullmatch(timeout)
            if match is None:
                raise Error(
                    f"BAO_CLIENT_TIMEOUT is {timeout!r}; it must be a "
                    f"number of seconds, or a number with one of the units "
                    f"ms, s, m and h"
                )
            number, unit = match.groups()
            timeout_s = float(number) * cls._SECONDS_IN[unit]
        return cls(
            addr=addr,
            token=token,
            tls_cacert=Path(tls_cacert) if tls_cacert else None,
            tls_server_name=environ.get("BAO_TLS_SERVER_NAME") or None,
            timeout_s=timeout_s,
        )

    def approle_login(
        self,
        role_id_path: Path,
        secret_id_path: Path,
        mount_point: str,
    ) -> None:
        """Log in with the AppRole credential in the two files. The client
        then sends the token of that login."""
        self.auth.approle.login(
            role_id=role_id_path.read_text().strip(),
            secret_id=secret_id_path.read_text().strip(),
            mount_point=mount_point,
        )


class ServerNameAdapter(requests.adapters.HTTPAdapter):
    """Expect `server_name` in the certificate of the server, and send it
    as the SNI, whatever the host of the URL is."""

    def __init__(self, server_name: str) -> None:
        # The initializer of the base class calls `init_poolmanager`.
        self.server_name = server_name
        requests.adapters.HTTPAdapter.__init__(self)

    @override
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        requests.adapters.HTTPAdapter.init_poolmanager(
            self, *args, server_hostname=self.server_name, **kwargs
        )


def is_transient(error: Exception) -> bool:
    """Tell if the same call can succeed later: OpenBao was not reached, or
    it answered that it failed by itself."""
    return isinstance(error, (requests.RequestException, *_SERVER_ERRORS))


class Error(Exception):
    """The environment does not say how to reach OpenBao; the message says
    why."""
