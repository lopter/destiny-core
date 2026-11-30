# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the shared OpenBao client: what it reads of the environment,
which server it accepts, and which errors another try can change."""

import contextlib
import hvac
import hvac.exceptions
import pytest
import requests
import socket

from pathlib import Path
from typing import NamedTuple

from clan_destiny import openbao
from clan_destiny.openbao import testing

APPROLE = "some-role"

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


TOKEN = "some-token"


class Arguments(NamedTuple):
    addr: str
    token: str | None
    tls_cacert: Path | None
    tls_server_name: str | None
    timeout_s: float


class ArgumentsOnly(openbao.Client):
    """Keep what `from_environment` gives to the initializer."""

    def __init__(
        self,
        addr: str,
        token: str | None,
        tls_cacert: Path | None,
        tls_server_name: str | None,
        timeout_s: float,
    ) -> None:
        self.arguments = Arguments(
            addr=addr,
            token=token,
            tls_cacert=tls_cacert,
            tls_server_name=tls_server_name,
            timeout_s=timeout_s,
        )


class EnvironmentCase(NamedTuple):
    environ: dict[str, str]
    expected: Arguments


_ENVIRONMENT_CASES: dict[str, EnvironmentCase] = {
    "the-address-alone": EnvironmentCase(
        environ={"BAO_ADDR": "https://openbao.example:8200"},
        expected=Arguments(
            addr="https://openbao.example:8200",
            token=TOKEN,
            tls_cacert=None,
            tls_server_name=None,
            timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
        ),
    ),
    "the-four-variables": EnvironmentCase(
        environ={
            "BAO_ADDR": "https://127.0.0.1:8200/",
            "BAO_CACERT": "/etc/ca.pem",
            "BAO_TLS_SERVER_NAME": "openbao.example",
            "BAO_CLIENT_TIMEOUT": "3",
        },
        expected=Arguments(
            addr="https://127.0.0.1:8200/",
            token=TOKEN,
            tls_cacert=Path("/etc/ca.pem"),
            tls_server_name="openbao.example",
            timeout_s=3.0,
        ),
    ),
    "a-timeout-with-a-unit": EnvironmentCase(
        environ={"BAO_ADDR": "http://x", "BAO_CLIENT_TIMEOUT": "1.5m"},
        expected=Arguments(
            addr="http://x",
            token=TOKEN,
            tls_cacert=None,
            tls_server_name=None,
            timeout_s=90.0,
        ),
    ),
    "empty-values-are-not-set": EnvironmentCase(
        environ={
            "BAO_ADDR": "http://x",
            "BAO_CACERT": "",
            "BAO_TLS_SERVER_NAME": "",
            "BAO_CLIENT_TIMEOUT": "",
        },
        expected=Arguments(
            addr="http://x",
            token=TOKEN,
            tls_cacert=None,
            tls_server_name=None,
            timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
        ),
    ),
    # `bao` reads these, and they change a request or its destination.
    "the-other-variables-are-not-read": EnvironmentCase(
        environ={
            "BAO_ADDR": "http://x",
            "VAULT_ADDR": "http://elsewhere",
            "BAO_TOKEN": "ambient",
            "BAO_NAMESPACE": "other",
            "BAO_WRAP_TTL": "5m",
            "BAO_CAPATH": "/etc/ssl/certs",
        },
        expected=Arguments(
            addr="http://x",
            token=TOKEN,
            tls_cacert=None,
            tls_server_name=None,
            timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
        ),
    ),
}


@pytest.mark.parametrize(
    argnames="environ, expected",
    argvalues=tuple(_ENVIRONMENT_CASES.values()),
    ids=tuple(_ENVIRONMENT_CASES),
)
def test_client_from_environment(
    environ: dict[str, str],
    expected: Arguments,
) -> None:
    client = ArgumentsOnly.from_environment(environ=environ, token=TOKEN)

    assert client.arguments == expected


_REFUSED_ENVIRONMENTS: dict[str, dict[str, str]] = {
    "no-address": {"BAO_CACERT": "/etc/ca.pem"},
    "an-empty-address": {"BAO_ADDR": ""},
    # `bao` falls back to this one; this client does not.
    "the-address-of-vault": {"VAULT_ADDR": "https://openbao.example:8200"},
    "a-timeout-that-is-not-a-duration": {
        "BAO_ADDR": "http://x",
        "BAO_CLIENT_TIMEOUT": "soon",
    },
    "a-timeout-with-two-units": {
        "BAO_ADDR": "http://x",
        "BAO_CLIENT_TIMEOUT": "1m30s",
    },
}


@pytest.mark.parametrize(
    argnames="environ",
    argvalues=tuple(_REFUSED_ENVIRONMENTS.values()),
    ids=tuple(_REFUSED_ENVIRONMENTS),
)
def test_client_from_environment_refuses(environ: dict[str, str]) -> None:
    with pytest.raises(openbao.Error, match="BAO_"):
        _ = openbao.Client.from_environment(environ=environ, token=TOKEN)


def test_client_from_environment_reads_the_environment_of_the_process(
    bao_dev: testing.BaoDev,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BAO_ADDR", bao_dev.addr)
    for name in ("BAO_CACERT", "BAO_TLS_SERVER_NAME", "BAO_CLIENT_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)

    client = openbao.Client.from_environment(token=bao_dev.root_token)

    assert client.auth.token.lookup_self()["data"]["policies"] == ["root"]


def test_client_sends_the_token_it_is_given(bao_dev: testing.BaoDev) -> None:
    client = bao_dev.client(token=bao_dev.root_token)

    assert client.auth.token.lookup_self()["data"]["policies"] == ["root"]


def test_client_takes_no_token_from_the_caller(
    bao_dev: testing.BaoDev,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # hvac reads both for a client that is made with no token.
    _ = (tmp_path / ".vault-token").write_text(bao_dev.root_token)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VAULT_TOKEN", bao_dev.root_token)
    ambient = hvac.Client(url=bao_dev.addr)
    assert ambient.auth.token.lookup_self()["data"]["policies"] == ["root"]

    client = bao_dev.client(token=None)

    with pytest.raises(hvac.exceptions.VaultError, match="permission denied"):
        _ = client.auth.token.lookup_self()


def test_client_uses_no_proxy_of_the_environment(
    bao_dev: testing.BaoDev,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with pytest.raises(requests.RequestException):
        _ = requests.get(url=f"{bao_dev.addr}/v1/sys/health", timeout=5.0)

    client = bao_dev.client(token=bao_dev.root_token)

    assert client.auth.token.lookup_self()["data"]["policies"] == ["root"]


class TLSCase(NamedTuple):
    #: The host of the URL: the certificate of the development server names
    #: both.
    host: str
    with_cacert: bool
    tls_server_name: str | None
    expected: ExpectedOutcome


_TLS_CASES: dict[str, TLSCase] = {
    "the-ca-and-the-host-of-the-url": TLSCase(
        host="127.0.0.1",
        with_cacert=True,
        tls_server_name=None,
        expected=contextlib.nullcontext(),
    ),
    "a-server-name-that-is-not-the-host-of-the-url": TLSCase(
        host="127.0.0.1",
        with_cacert=True,
        tls_server_name="localhost",
        expected=contextlib.nullcontext(),
    ),
    "a-server-name-that-the-certificate-does-not-have": TLSCase(
        host="127.0.0.1",
        with_cacert=True,
        tls_server_name="openbao.example",
        expected=pytest.raises(requests.exceptions.SSLError),
    ),
    # Without the CA, the public CAs are the ones that count, and none of
    # them signed this certificate.
    "no-ca": TLSCase(
        host="127.0.0.1",
        with_cacert=False,
        tls_server_name=None,
        expected=pytest.raises(requests.exceptions.SSLError),
    ),
    "no-ca-with-the-server-name": TLSCase(
        host="127.0.0.1",
        with_cacert=False,
        tls_server_name="localhost",
        expected=pytest.raises(requests.exceptions.SSLError),
    ),
}


@pytest.mark.parametrize(
    argnames="host, with_cacert, tls_server_name, expected",
    argvalues=tuple(_TLS_CASES.values()),
    ids=tuple(_TLS_CASES),
)
def test_client_checks_the_server(
    bao_dev_tls: testing.BaoDev,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    with_cacert: bool,
    tls_server_name: str | None,
    expected: ExpectedOutcome,
) -> None:
    assert bao_dev_tls.tls_cacert is not None
    # hvac and requests read these for a CA; the client must not.
    monkeypatch.setenv("VAULT_CACERT", str(bao_dev_tls.tls_cacert))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bao_dev_tls.tls_cacert))
    client = openbao.Client(
        addr=bao_dev_tls.addr.replace("127.0.0.1", host),
        token=bao_dev_tls.root_token,
        tls_cacert=bao_dev_tls.tls_cacert if with_cacert else None,
        tls_server_name=tls_server_name,
        timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
    )

    with expected:
        assert client.auth.token.lookup_self()["data"]["policies"] == ["root"]


def test_approle_login(bao_dev: testing.BaoDev, tmp_path: Path) -> None:
    root = bao_dev.client(token=bao_dev.root_token)
    _ = root.sys.enable_auth_method(method_type="approle")
    _ = root.write_data(path=f"auth/approle/role/{APPROLE}")
    role_id_path = tmp_path / "role-id"
    secret_id_path = tmp_path / "secret-id"
    role_id = root.read(path=f"auth/approle/role/{APPROLE}/role-id")
    secret_id = root.write_data(path=f"auth/approle/role/{APPROLE}/secret-id")
    # A file that a person wrote ends with a line break.
    _ = role_id_path.write_text(f"{role_id['data']['role_id']}\n")
    _ = secret_id_path.write_text(f"{secret_id['data']['secret_id']}\n")
    client = bao_dev.client(token=None)

    client.approle_login(
        role_id_path=role_id_path,
        secret_id_path=secret_id_path,
        mount_point="approle",
    )

    metadata = client.auth.token.lookup_self()["data"]["meta"]
    assert metadata["role_name"] == APPROLE


class TransientCase(NamedTuple):
    error: Exception
    expected: bool


_TRANSIENT_CASES: dict[str, TransientCase] = {
    "openbao-not-reached": TransientCase(
        error=requests.ConnectionError(), expected=True
    ),
    "a-call-that-timed-out": TransientCase(
        error=requests.Timeout(), expected=True
    ),
    "openbao-sealed": TransientCase(
        error=hvac.exceptions.VaultDown(), expected=True
    ),
    "openbao-failed-by-itself": TransientCase(
        error=hvac.exceptions.InternalServerError(), expected=True
    ),
    "a-request-that-openbao-refuses": TransientCase(
        error=hvac.exceptions.InvalidRequest(), expected=False
    ),
    "a-token-that-openbao-refuses": TransientCase(
        error=hvac.exceptions.Forbidden(), expected=False
    ),
    "a-path-that-does-not-exist": TransientCase(
        error=hvac.exceptions.InvalidPath(), expected=False
    ),
    "an-error-of-this-program": TransientCase(
        error=KeyError("data"), expected=False
    ),
}


@pytest.mark.parametrize(
    argnames="error, expected",
    argvalues=tuple(_TRANSIENT_CASES.values()),
    ids=tuple(_TRANSIENT_CASES),
)
def test_is_transient(error: Exception, expected: bool) -> None:
    assert openbao.is_transient(error) is expected


def test_no_server_is_transient() -> None:
    # A port that was free a moment ago, with nothing that listens on it.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    client = openbao.Client(
        addr=f"http://127.0.0.1:{port}",
        token=None,
        tls_cacert=None,
        tls_server_name=None,
        timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
    )

    with pytest.raises(requests.RequestException) as raised:
        _ = client.sys.read_health_status()

    assert openbao.is_transient(error=raised.value)
