# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the sshd-agent protocol (spec AR-1§3.3, AR-1§7.4).

Two layers:
  - error branches: fast unit tests over the click command with CliRunner +
    dobles, stubbing the one collaborator that makes each branch fire and
    asserting the exact (normative) error string on stderr (AR-1§3.3/AR-1§3.6);
  - happy path: an end-to-end integration test through real sshd that proves
    the agent authorises and execs rsync (AR-1§7.4.1).
"""

import os
import subprocess

import pytest

from pathlib import Path

from click.testing import CliRunner, Result
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.backups import config, ssh_ca, utils
from clan_destiny.backups import rsync as rsync_mod
from clan_destiny.backups.sshd_agent import auth_info
from clan_destiny.backups.sshd_agent import command as command_mod

CA_BODY = "AAAACABODYbase64"
HOST_BODY = "AAAAHOSTBODYbase64"
GOOD = auth_info.CertAuthInfo(host_key=HOST_BODY, ca_key=CA_BODY)


# --------------------------------------------------------------------------- #
# Error branches (unit, dobles + CliRunner)
# --------------------------------------------------------------------------- #


def _world(tmp_path: Path) -> tuple[config.Config, dict[str, str]]:
    """A Config + env where the happy path WOULD pass (parse is stubbed)."""
    for name in ("role_id", "secret_id", "host", "host.pub"):
        (tmp_path / name).write_text("x")
    ca_pub = tmp_path / "ca.pub"
    ca_pub.write_text(f"ssh-ed25519 {CA_BODY} backups-ca")
    user_auth = tmp_path / "user_auth"
    user_auth.write_text("publickey ssh-ed25519-cert-v01@openssh.com AAAA")

    cfg = config.Config(
        fqdn="server.test",
        jobs_by_name={
            "job1": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host="client.test",
                local_path="/s",
                remote_host="server.test",
                remote_path="/d",
            ),
            # A row of the fleet-wide table that neither end of this
            # connection serves: the caller owns it, but this host is not its
            # remote. Every host carries every row, so a real config has
            # these; the `third-party-job` case below is why that grants no
            # new power (AR-1§3.3).
            "job_elsewhere": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host="client.test",
                local_path="/s",
                remote_host="third.test",
                remote_path="/d",
            ),
        },
        ssh=config.SSH(
            ca=config.OpenBao(
                addr="https://vault.test:8200",
                role_id_path=tmp_path / "role_id",
                secret_id_path=tmp_path / "secret_id",
                engine_path="ssh-backups-ca",
                signer_role="sshd-agent",
                public_key_path=str(ca_pub),
            ),
            public_key_path=tmp_path / "host.pub",
            private_key_path=tmp_path / "host",
            known_hosts={HOST_BODY: "client.test"},
        ),
    )
    marker = rsync_mod.encode_request("job1", config.BackupAction.DUMP)
    env = {
        "SSH_CLIENT": "10.0.0.2 4242 22",
        "SSH_CONNECTION": "10.0.0.2 4242 10.0.0.1 22",
        "SSH_USER_AUTH": str(user_auth),
        "SSH_ORIGINAL_COMMAND": f"{marker} --server -loge. . /d",
    }
    return cfg, env


def _invoke(cfg: config.Config, env: dict[str, str]) -> Result:
    return CliRunner().invoke(command_mod.sshd_agent, [], obj=cfg, env=env)


# Every error branch has the same shape — a Config+env where the happy path
# WOULD pass, then ONE collaborator (or a tampered env) firing the branch —
# so the case selector fans out across a `world` (args), an `arrange_rejection`
# (the doubled-collaborator/env result) and an `expected_stderr` (expected).
@pytest.fixture
def world(tmp_path: Path) -> tuple[config.Config, dict[str, str]]:
    return _world(tmp_path)


@pytest.fixture(
    params=(
        "non-ed25519",
        "foreign-ca",
        "unknown-host-key",
        "undecodable-request",
        "unmounted-remote-path",
        "missing-remote-path",
        "bad-rsync-argv",
        "third-party-job",
    ),
)
def reject_case(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def arrange_rejection(
    reject_case: str,
    world: tuple[config.Config, dict[str, str]],
) -> None:
    """Stub the one collaborator (or tamper the env) that fires `reject_case`."""
    _, env = world
    user_auth = Path(env["SSH_USER_AUTH"])
    remote_path = Path("/d")
    if reject_case == "non-ed25519":
        expect(auth_info).parse.with_args(user_auth).and_raise(
            auth_info.InvalidAuthInfo("nope")
        ).once()
    elif reject_case == "foreign-ca":
        expect(auth_info).parse.with_args(user_auth).and_return(
            auth_info.CertAuthInfo(HOST_BODY, "WRONGCA")
        ).once()
    elif reject_case == "unknown-host-key":
        expect(auth_info).parse.with_args(user_auth).and_return(
            auth_info.CertAuthInfo("UNKNOWN", CA_BODY)
        ).once()
    elif reject_case == "undecodable-request":
        env["SSH_ORIGINAL_COMMAND"] = "garbage-marker --server -loge. . /d"
        expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
    elif reject_case == "unmounted-remote-path":
        expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
        expect(command_mod)._check_path_health.with_args(
            remote_path
        ).and_return(utils.PathHealth.NOT_MOUNTED).once()
    elif reject_case == "missing-remote-path":
        expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
        expect(command_mod)._check_path_health.with_args(
            remote_path
        ).and_return(utils.PathHealth.MISSING).once()
    elif reject_case == "bad-rsync-argv":
        # push-dump must NOT carry --sender; this fails argv validation, which
        # runs only after a healthy path check, so OK must be returned here.
        marker = rsync_mod.encode_request("job1", config.BackupAction.DUMP)
        env["SSH_ORIGINAL_COMMAND"] = f"{marker} --server --sender -loge. . /d"
        expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
        expect(command_mod)._check_path_health.with_args(
            remote_path
        ).and_return(utils.PathHealth.OK).once()
    elif reject_case == "third-party-job":
        # The table is fleet-wide, so a row this host serves neither end of is
        # present and findable by name. Authorization still needs BOTH
        # comparisons to hold: the caller IS this row's owner, so the
        # local_host check passes, and only the remote_host check stops it.
        # That is why a global table widens nothing (AR-1§3.3).
        marker = rsync_mod.encode_request(
            "job_elsewhere", config.BackupAction.DUMP
        )
        env["SSH_ORIGINAL_COMMAND"] = f"{marker} --server -loge. . /d"
        expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
    else:  # pragma: no cover - guards an unhandled case label
        raise AssertionError(reject_case)


@pytest.fixture
def expected_stderr(reject_case: str) -> str:
    return {
        "non-ed25519": "only ed25519 host public key are supported",
        "foreign-ca": "certificates can only be signed by the backups CA",
        "unknown-host-key": "not matching host for the presented public key",
        "undecodable-request":
            "Could not decode request from `SSH_ORIGINAL_COMMAND`",
        "unmounted-remote-path": "remote_path is not mounted",
        "missing-remote-path": "remote_path does not exist",
        "bad-rsync-argv": "Authorization failed",
        "third-party-job": "this host is not the remote for this job",
    }[reject_case]


def test_rejects(
    world: tuple[config.Config, dict[str, str]],
    arrange_rejection: None,
    expected_stderr: str,
) -> None:
    cfg, env = world
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert expected_stderr in result.stderr


def test_happy_path_execs_rsync(
    world: tuple[config.Config, dict[str, str]],
) -> None:
    cfg, env = world
    user_auth = Path(env["SSH_USER_AUTH"])
    expect(auth_info).parse.with_args(user_auth).and_return(GOOD).once()
    expect(command_mod)._check_path_health.with_args(Path("/d")).and_return(
        utils.PathHealth.OK
    ).once()
    # Stub execvp so it does not replace the test process; assert the argv.
    expect(os).execvp.with_args(
        "rsync", ["rsync", "--server", "-loge.", ".", "/d"]
    ).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


# --------------------------------------------------------------------------- #
# Happy path (integration, real sshd) — spec AR-1§7.4.1
# --------------------------------------------------------------------------- #


@pytest.fixture
def agent_config(tmp_path: Path, ssh_config: config.SSH) -> Path:
    """A Config deployed on the SERVER: this host is job1's remote_host, and
    the presented host key maps to the client's fqdn."""
    remote_dir = tmp_path / "dest"
    remote_dir.mkdir()
    host_key_body = ssh_config.public_key.read_text().split()[1]
    cfg = config.Config(
        fqdn="server.test",
        jobs_by_name={
            "job1": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host="client.test",
                local_path=str(tmp_path / "src"),
                remote_host="server.test",
                remote_path=str(remote_dir),
            )
        },
        ssh=config.SSH(
            ca=ssh_config.ca,
            public_key_path=ssh_config.public_key_path,
            private_key_path=ssh_config.private_key_path,
            known_hosts={host_key_body: "client.test"},
        ),
    )
    path = tmp_path / "agent_config.json"
    path.write_text(cfg.model_dump_json())
    return path


@pytest.fixture
def signer_force_command(cli_path: Path, agent_config: Path) -> str:
    # OVERRIDE of the conftest fixture: the forced command reads the agent
    # config, so sshd-agent on the server uses job1's definition.
    return f"{cli_path} -c {agent_config} sshd-agent"


def test_sshd_agent_end_to_end(
    sshd_port: int,
    ssh_ca_client: ssh_ca.Client,
    ssh_config: config.SSH,
    test_username: str,
    agent_config: Path,
    tmp_path: Path,
) -> None:
    """Client mints a cert (force-command fixed to the agent) and runs rsync
    with the request marker; the agent validates and execs `rsync --server`,
    so the data lands under the job's remote_path. Proves AR-1§3 end to end."""
    source = tmp_path / "src"
    source.mkdir()
    (source / "file.txt").write_text("hello")
    dest = tmp_path / "dest"  # == job1.remote_path

    # Trailing slash on the source so its *contents* land directly under the
    # remote_path (as real job configs are written, e.g. the VM test's
    # "/data/source/"); remote_path stays slash-less to match the job config.
    commander = rsync_mod.RsyncCommands(
        f"{test_username}@localhost",
        str(source) + "/",
        str(dest),
        remote_port=sshd_port,
    )
    with ssh_ca_client.issue_cert(
        "e2e", valid_principals=[test_username]
    ) as cert:
        cmd = list(
            commander.mirror_copy(
                config.BackupAction.DUMP,
                config.BackupDirection.PUSH,
                ssh_config.private_key_path,
                cert,
                job_name="job1",
            )
        )
        # Disable strict host-key checking for the loopback sshd, and forward
        # PYTHONPATH so the forced `clan-destiny-backups sshd-agent` on the
        # server can import the package + its deps (sshd_config.in has
        # `AcceptEnv PYTHONPATH`). Rewrite the --rsh token in place.
        for idx, tok in enumerate(cmd):
            if tok.startswith("--rsh="):
                cmd[idx] = (
                    tok
                    + " -F none"  # ignore any user ssh_config
                    + " -o StrictHostKeyChecking=no"
                    + " -o UserKnownHostsFile=/dev/null"
                    + " -o SendEnv=PYTHONPATH"
                )
                break
        subprocess.run(cmd, check=True, capture_output=True)

    assert (dest / "file.txt").read_text() == "hello"
