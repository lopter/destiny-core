# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the sshd-agent protocol (spec §3.3, §7.4).

Two layers:
  - error branches: fast unit tests over the click command with CliRunner +
    dobles, stubbing the one collaborator that makes each branch fire and
    asserting the exact (normative) error string on stderr (§3.3/§3.6);
  - happy path: an end-to-end integration test through real sshd that proves the
    agent authorises and execs rsync (§7.4.1) — a structural skeleton.
"""

import os

import pytest

from click.testing import CliRunner
from dobles import expect

from clan_destiny.backups import config
from clan_destiny.backups import rsync as rsync_mod
from clan_destiny.backups.sshd_agent import auth_info
from clan_destiny.backups.sshd_agent import command as command_mod

CA_BODY = "AAAACABODYbase64"
HOST_BODY = "AAAAHOSTBODYbase64"
GOOD = auth_info.CertAuthInfo(host_key=HOST_BODY, ca_key=CA_BODY)


# --------------------------------------------------------------------------- #
# Error branches (unit, dobles + CliRunner)
# --------------------------------------------------------------------------- #

def _world(tmp_path) -> tuple[config.Config, dict[str, str]]:
    """A Config + env where the happy path WOULD pass (parse is stubbed)."""
    for name in ("role_id", "secret_id", "host", "host.pub"):
        (tmp_path / name).write_text("x")
    ca_pub = tmp_path / "ca.pub"
    ca_pub.write_text(f"ssh-ed25519 {CA_BODY} backups-ca")
    user_auth = tmp_path / "user_auth"
    user_auth.write_text("publickey ssh-ed25519-cert-v01@openssh.com AAAA")

    cfg = config.Config(
        fqdn="server.test",
        jobs_by_name={"job1": config.BackupJob(
            type=config.BackupType.RSYNC, direction=config.BackupDirection.PUSH,
            local_host="client.test", local_path="/s",
            remote_host="server.test", remote_path="/d")},
        ssh=config.SSH(
            ca=config.OpenBao(
                addr="https://vault.test:8200",
                role_id_path=tmp_path / "role_id", secret_id_path=tmp_path / "secret_id",
                engine_path="ssh-backups-ca", signer_role="sshd-agent",
                public_key_path=str(ca_pub)),
            public_key_path=tmp_path / "host.pub", private_key_path=tmp_path / "host",
            known_hosts={HOST_BODY: "client.test"}),
    )
    marker = rsync_mod.encode_request("job1", config.BackupAction.DUMP)
    env = {
        "SSH_CLIENT": "10.0.0.2 4242 22",
        "SSH_CONNECTION": "10.0.0.2 4242 10.0.0.1 22",
        "SSH_USER_AUTH": str(user_auth),
        "SSH_ORIGINAL_COMMAND": f"{marker} --server -loge. . /d",
    }
    return cfg, env


def _invoke(cfg, env):
    return CliRunner().invoke(command_mod.sshd_agent, [], obj=cfg, env=env)


def test_rejects_non_ed25519(tmp_path):
    cfg, env = _world(tmp_path)
    expect(auth_info).parse.and_raise(auth_info.InvalidAuthInfo("nope")).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "only ed25519 host public key are supported" in result.stderr


def test_rejects_foreign_ca(tmp_path):
    cfg, env = _world(tmp_path)
    expect(auth_info).parse.and_return(auth_info.CertAuthInfo(HOST_BODY, "WRONGCA")).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "certificates can only be signed by the backups CA" in result.stderr


def test_rejects_unknown_host_key(tmp_path):
    cfg, env = _world(tmp_path)
    expect(auth_info).parse.and_return(auth_info.CertAuthInfo("UNKNOWN", CA_BODY)).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "not matching host for the presented public key" in result.stderr


def test_rejects_undecodable_request(tmp_path):
    cfg, env = _world(tmp_path)
    env["SSH_ORIGINAL_COMMAND"] = "garbage-marker --server -loge. . /d"
    expect(auth_info).parse.and_return(GOOD).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "Could not decode request from `SSH_ORIGINAL_COMMAND`" in result.stderr


def test_rejects_unmounted_remote_path(tmp_path):
    cfg, env = _world(tmp_path)
    expect(auth_info).parse.and_return(GOOD).once()
    expect(command_mod)._is_mounted.and_return(False).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "remote_path is not mounted" in result.stderr


def test_rejects_bad_rsync_argv(tmp_path):
    cfg, env = _world(tmp_path)
    # push-dump must NOT carry --sender; this should fail validation (§3.5/§3.7).
    marker = rsync_mod.encode_request("job1", config.BackupAction.DUMP)
    env["SSH_ORIGINAL_COMMAND"] = f"{marker} --server --sender -loge. . /d"
    expect(auth_info).parse.and_return(GOOD).once()
    expect(command_mod)._is_mounted.and_return(True).once()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "Authorization failed" in result.stderr


def test_happy_path_execs_rsync(tmp_path):
    cfg, env = _world(tmp_path)
    expect(auth_info).parse.and_return(GOOD).once()
    expect(command_mod)._is_mounted.and_return(True).once()
    # Stub execvp so it does not replace the test process; assert the exact argv.
    expect(os).execvp.with_args("rsync", ["rsync", "--server", "-loge.", ".", "/d"]).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


# --------------------------------------------------------------------------- #
# Happy path (integration, real sshd) — structural skeleton (§7.4.1)
# --------------------------------------------------------------------------- #

@pytest.fixture
def agent_config(tmp_path, ssh_config) -> "Path":  # noqa: F821
    """A Config deployed on the SERVER: this host is job1's remote_host, and the
    presented host key maps to the client's fqdn."""
    import socket  # noqa: F401  # (the agent compares config strings, not real DNS)
    remote_dir = tmp_path / "dest"; remote_dir.mkdir()
    host_key_body = ssh_config.public_key.read_text().split()[1]
    cfg = config.Config(
        fqdn="server.test",
        jobs_by_name={"job1": config.BackupJob(
            type=config.BackupType.RSYNC, direction=config.BackupDirection.PUSH,
            local_host="client.test", local_path=str(tmp_path / "src"),
            remote_host="server.test", remote_path=str(remote_dir))},
        ssh=config.SSH(
            ca=ssh_config.ca,
            public_key_path=ssh_config.public_key_path,
            private_key_path=ssh_config.private_key_path,
            known_hosts={host_key_body: "client.test"}),
    )
    path = tmp_path / "agent_config.json"
    path.write_text(cfg.model_dump_json())
    return path


@pytest.fixture
def signer_force_command(cli_path, agent_config) -> str:
    # OVERRIDE of the conftest fixture: the forced command reads the agent config.
    return f"{cli_path} -c {agent_config} sshd-agent"


def test_sshd_agent_end_to_end(sshd_port, ssh_ca_client, ssh_config, test_username,
                               agent_config, tmp_path):
    """Client mints a cert (force-command fixed to the agent) and runs rsync with
    the request marker; the agent validates and execs `rsync --server`, so the
    data lands under the job's remote_path. Proves §3 end to end."""
    import subprocess

    source = tmp_path / "src"; source.mkdir()
    (source / "file.txt").write_text("hello")
    dest = tmp_path / "dest"  # == job1.remote_path

    commander = rsync_mod.RsyncCommands(
        f"{test_username}@localhost", str(source), str(dest), remote_port=sshd_port)
    with ssh_ca_client.issue_cert("e2e", valid_principals=[test_username]) as cert:
        cmd = commander.mirror_copy(
            config.BackupAction.DUMP, config.BackupDirection.PUSH,
            ssh_config.private_key_path, cert, job_name="job1")
        # NOTE: disable strict host-key checking for the loopback sshd (the
        # baseline did this via ssh-keyscan into ~/.ssh/known_hosts, conftest
        # parlance); either pre-seed known_hosts here or run cmd through an ssh
        # wrapper that sets -o StrictHostKeyChecking=no -o UserKnownHostsFile=...
        ...
        subprocess.run(cmd, check=True, capture_output=True)

    assert (dest / "file.txt").read_text() == "hello"
