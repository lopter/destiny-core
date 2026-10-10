# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Test fixtures (spec AR-1§7.2).

Keeps the real `bao server -dev` + real `sshd -D` integration harness from
the baseline and adapts it to the locked-down role: the `sshd-agent` role
(default `force-command` + `allowed_critical_options = "none"`) is created in
its OWN fixture (`signer_role`) whose forced command can depend on a per-test
config path, which breaks the fixture cycle that would otherwise arise.
"""

import contextlib
import errno
import functools
import json
import os
import pwd
import pytest
import random
import re
import shutil
import smtplib
import socket
import string
import subprocess
import sys
import time
import threading

from collections.abc import Callable, Generator
from concurrent.futures import Future
from pathlib import Path
from typing import Any, NamedTuple, Self

from clan_destiny.backups import config, ssh_ca


TESTS_DIR = Path(__file__).parent
ENGINE_PATH = "ssh-backups-ca"
SIGNER_ROLE = "sshd-agent"  # CHANGED from baseline "backups-dump"


_LISTENER_PATTERN = re.compile(
    r"core\.cluster-listener\.tcp: starting listener: "
    r"listener_address=([^:]+):(\d+)"
)


class SSHKeyPair(NamedTuple):
    pub: str
    pub_path: Path
    priv: str
    priv_path: Path

    @classmethod
    def generate(cls, tmp_dir: Path, name: str) -> Self:
        priv_path = tmp_dir / name
        pub_path = tmp_dir / f"{name}.pub"
        _ = subprocess.run(
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-C",
                f"Test {name}",
                "-N",
                "",
                "-f",
                str(priv_path),
            ],
            check=True,
            capture_output=True,
        )
        return cls(
            pub=pub_path.read_text(),
            pub_path=pub_path,
            priv=priv_path.read_text(),
            priv_path=priv_path,
        )


def _bao_cmd(
    *args: str,
    addr: str,
    token: str,
    input: str | None = None,
    json_output: bool = True,
) -> dict[str, Any]:
    env = os.environ | {
        "BAO_ADDR": addr,
        "BAO_TOKEN": token,
        "BAO_FORMAT": "json",
    }
    result = subprocess.run(
        ["bao", *args],
        env=env,
        input=input,
        capture_output=True,
        text=True,
        check=True,
    )
    if json_output and result.stdout.strip():
        return json.loads(result.stdout)
    return {}


class BaoDev(NamedTuple):
    addr: str
    root_token: str
    bao: Callable[..., dict[str, Any]]


class _BlockedSMTP(smtplib.SMTP):
    """Stand-in for smtplib.SMTP that can never reach a real MTA.

    send_status_email does `smtplib.SMTP("localhost").sendmail(...)` in a
    try/except that delivers mail when localhost has an MTA. On a host
    running Postfix the suite would otherwise send real status emails to
    root. Constructing this raises, so no test (present or future) can open a
    real connection; send_status_email catches it and falls back to logging.

    Subclasses the real SMTP so the full method surface is present for
    `InstanceDouble("smtplib.SMTP")` verification in tests that DO stub the
    send path (their dobles `expect` re-patches over this guard).
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError(
            "smtplib.SMTP is blocked in the test suite; stub it explicitly "
            "(see tests/test_orchestrator_email.py::_capture_sent) to inspect "
            "a sent message."
        )


@pytest.fixture(autouse=True)
def _block_real_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    # Suite-wide guard: make it impossible for any test to contact a real
    # MTA, regardless of the host's mail setup. Tests that exercise the send
    # path stub smtplib.SMTP themselves (dobles `expect`), which re-patches
    # over this guard and wins for that test.
    monkeypatch.setattr(smtplib, "SMTP", _BlockedSMTP)


@pytest.fixture(autouse=True)
def _run_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ssh_ca writes ephemeral certs under /run (tmpfs) in production; under
    # pytest we run as a non-root user where /run is not writable, so point
    # the override at a per-test directory (spec AR-1§4.3 keeps /run in prod).
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)
    monkeypatch.setenv("CLAN_DESTINY_BACKUPS_RUNDIR", str(run_dir))


@pytest.fixture
def ssh_ca_keys(tmp_path: Path) -> SSHKeyPair:
    return SSHKeyPair.generate(tmp_path, name="ssh-ca")


@pytest.fixture
def ssh_host_keys(tmp_path: Path) -> SSHKeyPair:
    return SSHKeyPair.generate(tmp_path, name="host")


@pytest.fixture
def test_username() -> str:
    return pwd.getpwuid(os.getuid()).pw_name


@pytest.fixture
def bao_dev() -> Generator[BaoDev, None, None]:
    """Start `bao server -dev`, scrape its listener, yield a BaoDev, tear
    down. (Baseline start/snoop/teardown, with provisioning moved out.)"""
    root_token = "root-token"

    def openbao_addr_snooper() -> None:
        assert openbao.stderr is not None
        for line in openbao.stderr:
            _ = sys.stderr.write(line)
            _ = sys.stderr.flush()
            if addr_future.done():
                continue
            if (match := _LISTENER_PATTERN.search(line)) is not None:
                host = match.group(1)
                cluster_port = int(match.group(2))
                api_port = cluster_port - 1
                addr_future.set_result(f"http://{host}:{api_port}")

    cmd = [
        "bao",
        "server",
        "-dev",
        f"-dev-root-token-id={root_token}",
        "-dev-listen-address=127.0.0.1:0",
    ]
    openbao = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True)
    addr_future: Future[str] = Future()
    snooper_thread = threading.Thread(target=openbao_addr_snooper)
    snooper_thread.start()

    try:
        addr = addr_future.result(timeout=10.0)
        bao = functools.partial(_bao_cmd, addr=addr, token=root_token)
        yield BaoDev(addr=addr, root_token=root_token, bao=bao)
    finally:
        openbao.terminate()
        try:
            _ = openbao.wait(timeout=5)
        except subprocess.TimeoutExpired:
            openbao.kill()
            _ = openbao.wait()
        snooper_thread.join()


@pytest.fixture
def openbao_ssh_ca(
    bao_dev: BaoDev,
    ssh_ca_keys: SSHKeyPair,
    tmp_path: Path,
) -> config.OpenBao:
    """Mount the SSH engine, import the CA, set up the AppRole + signer
    policy. Does NOT create the role (that is `signer_role`, so the forced
    command can depend on a per-test config)."""
    bao = bao_dev.bao
    bao("secrets", "enable", "-path", ENGINE_PATH, "ssh", json_output=False)
    bao(
        "write",
        f"{ENGINE_PATH}/config/ca",
        f"private_key={ssh_ca_keys.priv}",
        f"public_key={ssh_ca_keys.pub}",
    )

    policy = (
        f'path "{ENGINE_PATH}/sign/{SIGNER_ROLE}" '
        '{ capabilities = ["create","update"] }'
    )
    bao(
        "policy",
        "write",
        "ssh-backups-signer",
        "-",
        input=policy,
        json_output=False,
    )
    bao("auth", "enable", "approle", json_output=False)
    bao(
        "write",
        "auth/approle/role/backup-client",
        "policies=ssh-backups-signer",
        "token_ttl=1h",
        "token_max_ttl=4h",
    )
    role_id = bao("read", "auth/approle/role/backup-client/role-id")["data"][
        "role_id"
    ]
    secret_id = bao("write", "-f", "auth/approle/role/backup-client/secret-id")[
        "data"
    ]["secret_id"]

    role_id_path = tmp_path / "role_id"
    role_id_path.write_text(role_id)
    secret_id_path = tmp_path / "secret_id"
    secret_id_path.write_text(secret_id)

    return config.OpenBao(
        addr=bao_dev.addr,
        role_id_path=role_id_path,
        secret_id_path=secret_id_path,
        auth_approle_path="approle",
        engine_path=ENGINE_PATH,
        signer_role=SIGNER_ROLE,
        public_key_path=str(ssh_ca_keys.pub_path),  # the CA public key (AR-1§1.4)
    )


@pytest.fixture
def cli_path() -> Path:
    # The dev shim that puts the package on sys.path then calls main.
    return Path(__file__).parent.parent / "bin/clan-destiny-backups"


@pytest.fixture
def signer_force_command(cli_path: Path) -> str:
    """Default forced command for the role.

    Tests that need the agent to read a specific config (the sshd-agent
    integration test) OVERRIDE this fixture to append `-c <config>`. Keeping
    it a separate fixture is what lets the role's force-command depend on a
    per-test config without a fixture cycle.
    """
    return f"{cli_path} sshd-agent"


@pytest.fixture
def signer_role(
    bao_dev: BaoDev,
    openbao_ssh_ca: config.OpenBao,
    signer_force_command: str,
    test_username: str,
) -> None:
    """Create the locked-down sshd-agent role (spec AR-1§6.2 step 6, AR-1§7.2).

    Depends on `openbao_ssh_ca` so the `ssh-backups-ca` engine is mounted
    before the role (under that mount) is written.
    """
    role_config = json.dumps(
        {
            "key_type": "ca",
            "allow_user_certificates": True,
            "allow_user_key_ids": True,
            "default_user": "root",
            # tests connect as the invoking user; production uses only root.
            "allowed_users": f"root,{test_username}",
            "ttl": "1h",
            "max_ttl": "24h",
            "default_critical_options": {"force-command": signer_force_command},
            "allowed_critical_options": "none",
            "default_extensions": {},
            "allowed_extensions": "",
        }
    )
    bao_dev.bao(
        "write",
        f"{ENGINE_PATH}/roles/{SIGNER_ROLE}",
        "-",
        input=role_config,
    )


@pytest.fixture
def ssh_config(
    openbao_ssh_ca: config.OpenBao,
    ssh_host_keys: SSHKeyPair,
) -> config.SSH:
    # known_hosts defaults to {}; the sshd-agent tests build a Config with a
    # populated known_hosts themselves.
    return config.SSH(
        ca=openbao_ssh_ca,
        public_key_path=ssh_host_keys.pub_path,
        private_key_path=ssh_host_keys.priv_path,
    )


@pytest.fixture
def ssh_ca_client(
    signer_role: None,
    ssh_config: config.SSH,
) -> ssh_ca.Client:
    # Depends on signer_role so the role exists before issue_cert signs.
    return ssh_ca.Client(ssh_config)


@pytest.fixture
def sshd_port(
    tmp_path: Path,
    ssh_ca_keys: SSHKeyPair,
    ssh_host_keys: SSHKeyPair,
) -> Generator[int, None, None]:
    sshd_config = tmp_path / "sshd_config"

    template_values: dict[str, str] = {
        "privateHostKeyPath": str(ssh_host_keys.priv_path),
        "authorizedKeysPath": str(),
        "trustedUserCAKeysPath": str(ssh_ca_keys.pub_path),
    }

    eprint = functools.partial(print, file=sys.stderr)

    @contextlib.contextmanager
    def sshd() -> Generator[None, None, None]:
        # `sshd` wants to be called from its full path:
        sshd_path = shutil.which("sshd")
        assert sshd_path is not None, "Could not find `sshd` in `PATH`"
        cmd = [sshd_path, "-D", "-e", "-f", str(sshd_config)]
        p = subprocess.Popen(cmd)
        yield
        p.terminate()
        rc = p.wait()
        eprint(f"sshd return code = {rc}")

    for _ in range(3):
        port = random.randint(1025, 2**16 - 1)
        template_values["port"] = str(port)
        sshd_config_in = Path(TESTS_DIR / "sshd_config.in")
        sshd_config_tpl = string.Template(sshd_config_in.read_text())
        assert sshd_config_tpl.is_valid()
        sshd_config_rendered = sshd_config_tpl.substitute(template_values)
        assert sshd_config.write_text(sshd_config_rendered) > 0
        with sshd():
            for _ in range(3):
                try:
                    s = socket.create_connection(("127.0.0.1", port))
                    break
                except OSError as ex:
                    if ex.errno != errno.ECONNREFUSED:
                        addr = f"127.0.0.1:{port}"
                        eprint(f"Connection refused for sshd at {addr}")
                        raise
                    time.sleep(0.05)  # give some time to sshd to start
            else:
                eprint("couldn't connect to sshd, trying another port")
                continue
            try:
                s.settimeout(0.05)
                if not s.recv(256).startswith(b"SSH-2.0-OpenSSH"):
                    eprint("invalid ssh banner, trying another port")
                    continue
            except TimeoutError:
                eprint("couldn't get ssh banner, trying another port")
                continue
            finally:
                s.close()

            yield port
            return

    # This is either unlucky or something else is up:
    pytest.fail("Could not start `sshd` after trying 3 random ports")
