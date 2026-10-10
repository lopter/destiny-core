# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for tests/conftest.py (spec §7.2).

Keeps the real `bao server -dev` + real `sshd -D` integration harness from the
baseline (destiny-core 63f414d, tests/conftest.py) and adapts it to the locked-
down role: the `sshd-agent` role with default `force-command` and
`allowed_critical_options = "none"` is created in its OWN fixture (`signer_role`)
whose forced command can depend on a per-test config path, which breaks the
fixture cycle that would otherwise arise.

UNCHANGED, reuse verbatim from the baseline (cited by line):
  - SSHKeyPair + .generate (36-66), ssh_ca_keys (69-71), ssh_host_keys (217-219)
  - test_username (74-76)
  - _bao_cmd (192-214), the _LISTENER_PATTERN regex (31-33)
  - the bao-dev start/stderr-snoop/teardown machinery (89-115, 182-189), here
    repackaged behind `bao_dev`
  - the sshd_port fixture and its sshd() contextmanager (239-301)
"""

import functools
import json

import pytest

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, NamedTuple

from clan_destiny.backups import config, ssh_ca

ENGINE_PATH = "ssh-backups-ca"
SIGNER_ROLE = "sshd-agent"   # CHANGED from baseline "backups-dump"


class BaoDev(NamedTuple):
    addr: str
    root_token: str
    bao: Callable[..., dict[str, Any]]   # functools.partial(_bao_cmd, addr=, token=)


@pytest.fixture
def bao_dev() -> Generator[BaoDev, None, None]:
    """Start `bao server -dev`, scrape its listener, yield a BaoDev, tear down.

    Body is the baseline `openbao_ssh_ca` start/snoop/teardown (conftest.py:89-115,
    182-189) with the provisioning moved out to `openbao_ssh_ca`/`signer_role`.
    """
    ...  # yield BaoDev(addr, root_token, functools.partial(_bao_cmd, addr=addr, token=root_token))


@pytest.fixture
def openbao_ssh_ca(bao_dev: BaoDev, ssh_ca_keys, tmp_path: Path) -> config.OpenBao:
    """Mount the SSH engine, import the CA, set up the AppRole + signer policy.

    Does NOT create the role (that is `signer_role`, so the forced command can
    depend on a per-test config).
    """
    bao = bao_dev.bao
    bao("secrets", "enable", "-path", ENGINE_PATH, "ssh", json_output=False)
    bao("write", f"{ENGINE_PATH}/config/ca",
        f"private_key={ssh_ca_keys.priv}", f"public_key={ssh_ca_keys.pub}")

    policy = f'path "{ENGINE_PATH}/sign/{SIGNER_ROLE}" {{ capabilities = ["create","update"] }}'
    bao("policy", "write", "ssh-backups-signer", "-", input=policy, json_output=False)
    bao("auth", "enable", "approle", json_output=False)
    bao("write", "auth/approle/role/backup-client",
        "policies=ssh-backups-signer", "token_ttl=1h", "token_max_ttl=4h")
    role_id = bao("read", "auth/approle/role/backup-client/role-id")["data"]["role_id"]
    secret_id = bao("write", "-f", "auth/approle/role/backup-client/secret-id")["data"]["secret_id"]

    role_id_path = tmp_path / "role_id"; role_id_path.write_text(role_id)
    secret_id_path = tmp_path / "secret_id"; secret_id_path.write_text(secret_id)

    return config.OpenBao(
        addr=bao_dev.addr,
        role_id_path=role_id_path,
        secret_id_path=secret_id_path,
        auth_approle_path="approle",
        tls_cacert=None,
        tls_server_name=None,
        engine_path=ENGINE_PATH,
        signer_role=SIGNER_ROLE,
        public_key_path=str(ssh_ca_keys.pub_path),   # NEW (§1.4): the CA public key
    )


@pytest.fixture
def cli_path() -> Path:
    # The dev shim that puts the package on sys.path then calls main (baseline
    # test_sshd_agent.py:41).
    return Path(__file__).parent.parent / "bin/clan-destiny-backups"


@pytest.fixture
def signer_force_command(cli_path: Path) -> str:
    """Default forced command for the role.

    Tests that need the agent to read a specific config (the sshd-agent
    integration test) OVERRIDE this fixture to append `-c <config>` — see
    test_sshd_agent.py. Keeping it a separate fixture is what lets the role's
    force-command depend on a per-test config without a fixture cycle.
    """
    return f"{cli_path} sshd-agent"


@pytest.fixture
def signer_role(bao_dev: BaoDev, signer_force_command: str, test_username: str) -> None:
    """Create the locked-down sshd-agent role (spec §6.2 step 6, §7.2)."""
    role_config = json.dumps({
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
    })
    bao_dev.bao("write", f"{ENGINE_PATH}/roles/{SIGNER_ROLE}", "-", input=role_config)


@pytest.fixture
def ssh_config(openbao_ssh_ca: config.OpenBao, ssh_host_keys) -> config.SSH:
    # known_hosts defaults to {}; the sshd-agent tests build a Config with a
    # populated known_hosts themselves.
    return config.SSH(
        ca=openbao_ssh_ca,
        public_key_path=ssh_host_keys.pub_path,
        private_key_path=ssh_host_keys.priv_path,
    )


@pytest.fixture
def ssh_ca_client(signer_role: None, ssh_config: config.SSH) -> ssh_ca.Client:
    # Depends on signer_role so the role exists before issue_cert signs.
    return ssh_ca.Client(ssh_config)
