"""The `sshd-agent` command: the server-side authn/authz/validate/exec
pipeline run by sshd as the forced command (spec §3.3).

The endpoint health check is wrapped in a module-level `_check_path_health`
helper so unit tests can stub it without fighting asyncio (§7.4.2). Error
strings are normative byte-for-byte (§3.3, §3.6, §3.9).
"""

import asyncio
import json
import os
import shlex
import sys

from pathlib import Path
from typing import NoReturn

import click

from clan_destiny.backups import config, utils
from clan_destiny.backups import rsync as rsync_mod
from . import auth_info


def _fail(message: str) -> NoReturn:
    sys.stderr.write(
        "clan-destiny-backups: "
        + json.dumps({"error": message}, separators=(",", ":"))
        + "\n"
    )
    raise SystemExit(1)


def _check_path_health(path: Path) -> utils.PathHealth:
    # Thin sync wrapper around the async util so error-branch tests can stub
    # this one function (§7.4.2) instead of exercising findmnt or dobles'
    # async wrap.
    return asyncio.run(utils.check_path_health(path))


def _ca_key_token(public_key_path: str) -> str:
    # The CA .pub file is "ssh-ed25519 <base64> [comment]"; take the body.
    parts = Path(public_key_path).read_text().split()
    if len(parts) < 2:
        _fail(
            "Authentication failed: certificates can only be signed "
            "by the backups CA"
        )
    return parts[1]


@click.command(name="sshd-agent", help=__doc__)
@click.option("--ssh-client", envvar="SSH_CLIENT", required=True)
@click.option("--ssh-connection", envvar="SSH_CONNECTION", required=True)
@click.option(
    "--ssh-user-auth",
    envvar="SSH_USER_AUTH",
    required=True,
    type=click.Path(exists=True, readable=True, path_type=Path),
)
@click.option(
    "--ssh-original-command", envvar="SSH_ORIGINAL_COMMAND", required=True
)
@click.pass_context
def sshd_agent(
    ctx: click.Context,
    ssh_client: str,
    ssh_connection: str,
    ssh_user_auth: Path,
    ssh_original_command: str,
) -> None:
    cfg: config.Config = ctx.obj
    assert cfg.ssh is not None, "sshd-agent requires ssh config"

    # 1. Parse the presented certificate (§3.2). Non-ed25519 -> ed25519 err.
    try:
        info = auth_info.parse(ssh_user_auth)
    except auth_info.InvalidAuthInfo:
        _fail(
            "Authentication failed: only ed25519 host public key are supported"
        )

    # 2. Pin the CA (§3.3 step 2).
    if info.ca_key != _ca_key_token(cfg.ssh.ca.public_key_path):
        _fail(
            "Authentication failed: certificates can only be signed "
            "by the backups CA"
        )

    # 3. Identify the caller (§3.3 step 3).
    from_fqdn = cfg.ssh.known_hosts.get(info.host_key)
    if from_fqdn is None:
        _fail(
            "Authentication failed: not matching host for the presented "
            "public key"
        )

    # 4. Decode the request marker out of SSH_ORIGINAL_COMMAND (§3.6).
    tokens = shlex.split(ssh_original_command)
    if not tokens:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    marker = tokens.pop(0)
    try:
        job_name, action_value = rsync_mod.decode_request(marker)
    except ValueError:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    action = config.BackupAction(action_value)

    # 5. Authorise the job (§3.3 step 5).
    job = cfg.jobs_by_name.get(job_name)
    if job is None:
        _fail("Authorization failed: unknown job")
    if from_fqdn != job.local_host:
        _fail("Authorization failed: caller is not the owner of this job")
    if cfg.fqdn != job.remote_host:
        _fail("Authorization failed: this host is not the remote for this job")
    if job.type != config.BackupType.RSYNC:
        _fail("Authorization failed: not an rsync job")
    assert job.remote_path is not None

    # 6. Endpoint health check (§3.3 step 6): the remote_path must exist and
    # live on a mounted filesystem before we accept a transfer into it.
    health = _check_path_health(Path(job.remote_path))
    if health is utils.PathHealth.MISSING:
        _fail("Authorization failed: remote_path does not exist")
    if health is utils.PathHealth.NOT_MOUNTED:
        _fail("Authorization failed: remote_path is not mounted")

    # 7. Validate the rsync argv (§3.7).
    try:
        argv = rsync_mod.validate_server_command(
            tokens,
            action=action,
            direction=job.direction,
            remote_path=job.remote_path,
        )
    except rsync_mod.RsyncValidationError as ex:
        _fail(f"Authorization failed: {ex}")

    # 8. Exec rsync (§3.8); replaces the process so rsync owns the SSH stdio.
    os.execvp("rsync", argv)
