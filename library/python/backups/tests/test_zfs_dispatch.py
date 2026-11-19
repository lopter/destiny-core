# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the sshd-agent ZFS dispatch (spec AR-2§7.3).

The agent decodes the op, re-runs the AR-1§3.3 critical path (steps 1-5 are shared
with rsync and run BEFORE the type dispatch), then dispatches POLYMORPHICALLY via
`req.serve(ctx)` — no `match` on the request type. These tests stub the auth
(`auth_info.parse`) and the zfs side-effect seams (`dataset_exists`/`parent_exists`/
`run_recv_and_stamp`/`run_retention`/`assert_resume_token_targets`, `os.execvp`)
and assert op-aware readiness/bootstrap, the retention dump-push gate, the
resume-token re-pin, and that a dump `recv` is run-and-stamped (not exec'd).
"""

import os

from pathlib import Path

from click.testing import CliRunner, Result
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.backups import config, zfs
from clan_destiny.backups.sshd_agent import auth_info
from clan_destiny.backups.sshd_agent import command as command_mod

CA_BODY = "AAAACABODYbase64"
HOST_BODY = "AAAAHOSTBODYbase64"
GOOD = auth_info.CertAuthInfo(host_key=HOST_BODY, ca_key=CA_BODY)
RETENTION = config.ZfsRetention(keep_last=3)


def _cfg(tmp_path: Path, *, direction: config.BackupDirection) -> config.Config:
    for name in ("role_id", "secret_id", "host", "host.pub"):
        (tmp_path / name).write_text("x")
    ca_pub = tmp_path / "ca.pub"
    ca_pub.write_text(f"ssh-ed25519 {CA_BODY} backups-ca")
    return config.Config(
        fqdn="server.test",
        jobs_by_name={
            "job1": config.BackupJob(
                type=config.BackupType.ZFS,
                direction=direction,
                local_host="client.test",
                local_path="tank/source",
                remote_host="server.test",
                remote_path="tank/backup",
                zfs_retention=RETENTION,
            )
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


def _env(tmp_path: Path, marker: str) -> dict[str, str]:
    user_auth = tmp_path / "user_auth"
    user_auth.write_text("publickey ssh-ed25519-cert-v01@openssh.com AAAA")
    # For zfs, SSH_ORIGINAL_COMMAND is EXACTLY the marker (no trailing argv).
    return {
        "SSH_CLIENT": "10.0.0.2 4242 22",
        "SSH_CONNECTION": "10.0.0.2 4242 10.0.0.1 22",
        "SSH_USER_AUTH": str(user_auth),
        "SSH_ORIGINAL_COMMAND": marker,
    }


def _user_auth(env: dict[str, str]) -> Path:
    return Path(env["SSH_USER_AUTH"])


def _invoke(cfg: config.Config, env: dict[str, str]) -> Result:
    return CliRunner().invoke(command_mod.sshd_agent, [], obj=cfg, env=env)


# --------------------------------------------------------------------------- #
# Steps 1-5 run BEFORE the type dispatch (a CA-pin failure rejects zfs too)
# --------------------------------------------------------------------------- #


def test_ca_pin_rejects_zfs_before_dispatch(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    marker = zfs.ZfsListRequest(job_name="job1", action="dump").encode()
    env = _env(tmp_path, marker)
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(
        auth_info.CertAuthInfo(HOST_BODY, "WRONGCA")
    ).once()
    expect(zfs).parent_exists.never()
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "certificates can only be signed by the backups CA" in result.stderr


# --------------------------------------------------------------------------- #
# Op-aware readiness / bootstrap (AR-2§3.3)
# --------------------------------------------------------------------------- #


def test_list_execs_when_dataset_exists(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(tmp_path, zfs.ZfsListRequest(job_name="job1", action="dump").encode())
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(True).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(True).once()
    expect(os).execvp.with_args("zfs", zfs.list_argv("tank/backup")).and_raise(
        SystemExit(0)
    ).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


def test_list_leaf_absent_is_positive_bootstrap_exit_0(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(tmp_path, zfs.ZfsListRequest(job_name="job1", action="dump").encode())
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(True).once()
    # leaf absent
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(False).once()
    # MUST exit 0 with empty stdout, NOT exec `zfs list` (the bootstrap signal).
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code == 0
    assert result.stdout == ""


def test_list_rejected_when_parent_missing(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(tmp_path, zfs.ZfsListRequest(job_name="job1", action="dump").encode())
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(False).once()
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "remote dataset parent does not exist" in result.stderr


def test_send_requires_dataset_to_exist(tmp_path: Path) -> None:
    # dump-pull: server is the sender, so a send is gate-accepted, but the
    # readiness check requires the (source) dataset to exist.
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PULL)
    env = _env(
        tmp_path,
        zfs.ZfsSendRequest(job_name="job1", action="dump", target="s").encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(False).once()
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "remote dataset does not exist" in result.stderr


# --------------------------------------------------------------------------- #
# Direction gate via the dispatch (a wrong-direction op is rejected)
# --------------------------------------------------------------------------- #


def test_send_on_dump_push_is_a_direction_flip_rejection(tmp_path: Path) -> None:
    # dump-push: the server is the RECEIVER, so a `send` op is an attempted exfil
    # flip — rejected by the direction gate (AR-2§3.6).
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(
        tmp_path,
        zfs.ZfsSendRequest(job_name="job1", action="dump", target="s").encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(True).once()
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "server is not the sender" in result.stderr


# --------------------------------------------------------------------------- #
# Resume-token server-side pin is called before exec (AR-2§3.6)
# --------------------------------------------------------------------------- #


def test_resume_send_calls_pin_then_execs(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PULL)
    env = _env(
        tmp_path,
        zfs.ZfsSendRequest(
            job_name="job1", action="dump", resume_token="1-aa-bb-cc"
        ).encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(True).once()
    expect(zfs).assert_resume_token_targets.with_args(
        "1-aa-bb-cc", "tank/backup"
    ).once()
    expect(os).execvp.with_args(
        "zfs", ["zfs", "send", "-t", "1-aa-bb-cc"]
    ).and_raise(SystemExit(0)).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


def test_resume_send_pin_failure_rejects(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PULL)
    env = _env(
        tmp_path,
        zfs.ZfsSendRequest(
            job_name="job1", action="dump", resume_token="1-aa-bb-cc"
        ).encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(True).once()
    expect(zfs).assert_resume_token_targets.with_args(
        "1-aa-bb-cc", "tank/backup"
    ).and_raise(
        zfs.ZfsValidationError("resume token does not reference the pinned dataset")
    ).once()
    expect(os).execvp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "does not reference the pinned dataset" in result.stderr


# --------------------------------------------------------------------------- #
# Retention gating (dump-push only) — the broadest destructive authority
# --------------------------------------------------------------------------- #


def test_retention_runs_on_dump_push(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(
        tmp_path,
        zfs.ZfsRetentionRequest(job_name="job1", action="dump").encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).dataset_exists.with_args("tank/backup").and_return(True).once()
    expect(zfs).run_retention.with_args(
        "tank/backup",
        policy=RETENTION,
        name_prefix="clan-destiny-backups:",
    ).and_raise(SystemExit(0)).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


def test_retention_rejected_on_pull_cell(tmp_path: Path) -> None:
    # A retention op on the PULL job (server is the sender) is rejected — the
    # hostile-cell case (AR-2§7.4.1), here at the unit level.
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PULL)
    env = _env(
        tmp_path,
        zfs.ZfsRetentionRequest(job_name="job1", action="dump").encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).run_retention.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "retention is only permitted on the dump-push server" in result.stderr


# --------------------------------------------------------------------------- #
# A dump `recv` is run-and-stamped (subprocess), `recv -A` execs (AR-2§3.8)
# --------------------------------------------------------------------------- #


def test_dump_recv_is_run_and_stamped_not_exec(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)  # dump-push: server recv
    env = _env(
        tmp_path, zfs.ZfsRecvRequest(job_name="job1", action="dump").encode()
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(True).once()
    expect(os).execvp.never()  # NOT exec'd — it must survive to stamp
    expect(zfs).run_recv_and_stamp.with_args(
        ["zfs", "receive", "-s", "-u", "-o", "readonly=on",
         "-o", "canmount=noauto", "-x", "net.clan-destiny.backups:received_at",
         "tank/backup"],
        pinned_dataset="tank/backup",
        sync_snap_prefix="clan-destiny-backups:",
    ).and_raise(SystemExit(0)).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


def test_recv_abort_execs(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PUSH)
    env = _env(
        tmp_path,
        zfs.ZfsRecvRequest(job_name="job1", action="dump", abort=True).encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(True).once()
    expect(zfs).run_recv_and_stamp.never()
    expect(os).execvp.with_args(
        "zfs", ["zfs", "receive", "-A", "tank/backup"]
    ).and_raise(SystemExit(0)).once()
    result = _invoke(cfg, env)
    assert result.exit_code == 0


def test_recv_on_pull_is_restore_pull_refused(tmp_path: Path) -> None:
    # restore-pull: a server receive on a restore must be refused (AR-2§2.5.3). Build
    # a recv with action=restore on the pull job (server is the receiver there).
    cfg = _cfg(tmp_path, direction=config.BackupDirection.PULL)
    env = _env(
        tmp_path,
        zfs.ZfsRecvRequest(job_name="job1", action="restore").encode(),
    )
    expect(auth_info).parse.with_args(_user_auth(env)).and_return(GOOD).once()
    expect(zfs).parent_exists.with_args("tank/backup").and_return(True).once()
    expect(os).execvp.never()
    expect(zfs).run_recv_and_stamp.never()
    result = _invoke(cfg, env)
    assert result.exit_code != 0
    assert "only permitted for dump" in result.stderr


# --------------------------------------------------------------------------- #
# Unsupported job type
# --------------------------------------------------------------------------- #


def test_no_match_on_request_type_in_source() -> None:
    # The dispatch is polymorphic (req.serve), NOT a match on the request type
    # (AR-2§3.6/AR-2§3.10). Guard against a regression that reintroduces one.
    import inspect

    # sshd_agent is a click Command; inspect its callback (the function body).
    callback = command_mod.sshd_agent.callback
    assert callback is not None
    src = inspect.getsource(callback)
    assert "ZfsListRequest" not in src
    assert "ZfsSendRequest" not in src
    assert "ZfsRecvRequest" not in src
