# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A development OpenBao for the tests of the packages that use OpenBao.

`dev_server` runs one. The `bao_dev` fixture of
`clan_destiny.openbao.pytest_plugin` gives one to a test. Both need the
`bao` command."""

import contextlib
import hvac
import json
import os
import re
import requests
import subprocess
import sys
import threading
import time

from collections.abc import Generator
from concurrent.futures import Future
from pathlib import Path
from typing import Any, NamedTuple

from clan_destiny import openbao

__all__ = (
    "BaoDev",
    "dev_server",
)

ROOT_TOKEN = "root-token"
STARTUP_TIMEOUT_S = 10.0
STARTUP_POLL_INTERVAL_S = 0.05
STOP_TIMEOUT_S = 5.0
#: The name that `bao server -dev-tls` gives to the certificate of its CA.
TLS_CA_NAME = "vault-ca.pem"

_LISTENER_PATTERN = re.compile(
    r"core\.cluster-listener\.tcp: starting listener: "
    r"listener_address=([^:]+):(\d+)"
)


class BaoDev(NamedTuple):
    addr: str
    root_token: str
    #: The CA of the server when it uses TLS.
    tls_cacert: Path | None

    def client(self, token: str | None) -> openbao.Client:
        """A client that sends `token`, or no token for a login."""
        return openbao.Client(
            addr=self.addr,
            token=token,
            tls_cacert=self.tls_cacert,
            tls_server_name=None,
            timeout_s=openbao.Client.DEFAULT_TIMEOUT_S,
        )

    def bao(
        self,
        *args: str,
        input: str | None = None,
        json_output: bool = True,
    ) -> dict[str, Any]:
        """Run the `bao` command with the root token."""
        env = os.environ | {
            "BAO_ADDR": self.addr,
            "BAO_TOKEN": self.root_token,
            "BAO_FORMAT": "json",
        }
        if self.tls_cacert is not None:
            env["BAO_CACERT"] = str(self.tls_cacert)
        result = subprocess.run(
            ["bao", *args],
            env=env,
            input=input,
            capture_output=True,
            text=True,
            check=True,
        )
        output: dict[str, Any] = {}
        if json_output and result.stdout.strip():
            output = json.loads(result.stdout)
        return output


@contextlib.contextmanager
def dev_server(tls_cert_dir: Path | None) -> Generator[BaoDev]:
    """Run `bao server -dev` on a free port until the block ends.

    With `tls_cert_dir`, the server uses TLS, and writes its CA and its
    certificate, for `localhost` and `127.0.0.1`, in that directory."""
    scheme = "http"
    tls_cacert = None
    cmd = [
        "bao",
        "server",
        "-dev",
        f"-dev-root-token-id={ROOT_TOKEN}",
        "-dev-listen-address=127.0.0.1:0",
        # Without this, the server writes its root token to
        # `~/.vault-token`, and stops when it cannot.
        "-dev-no-store-token",
    ]
    if tls_cert_dir is not None:
        scheme = "https"
        tls_cacert = tls_cert_dir / TLS_CA_NAME
        cmd += ["-dev-tls", f"-dev-tls-cert-dir={tls_cert_dir}"]

    def openbao_addr_snooper() -> None:
        assert server.stderr is not None
        for line in server.stderr:
            _ = sys.stderr.write(line)
            _ = sys.stderr.flush()
            if addr_future.done():
                continue
            if (match := _LISTENER_PATTERN.search(line)) is not None:
                host = match.group(1)
                # The server listens on port 0, which its start message
                # repeats. The cluster port is the port of the API plus one.
                api_port = int(match.group(2)) - 1
                addr_future.set_result(f"{scheme}://{host}:{api_port}")

    server = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True)
    addr_future: Future[str] = Future()
    snooper_thread = threading.Thread(target=openbao_addr_snooper)
    snooper_thread.start()

    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        addr = addr_future.result(timeout=STARTUP_TIMEOUT_S)
        dev = BaoDev(addr=addr, root_token=ROOT_TOKEN, tls_cacert=tls_cacert)
        # The server accepts connections before it can answer, and before
        # its root token exists.
        root = dev.client(token=ROOT_TOKEN)
        while True:
            try:
                root.auth.token.lookup_self()
                break
            except (requests.RequestException, hvac.exceptions.VaultError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(STARTUP_POLL_INTERVAL_S)
        yield dev
    finally:
        server.terminate()
        try:
            _ = server.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            server.kill()
            _ = server.wait()
        snooper_thread.join()
