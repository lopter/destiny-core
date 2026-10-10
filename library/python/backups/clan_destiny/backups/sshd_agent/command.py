# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `sshd-agent` command: the server-side authn/authz/validate/exec
pipeline run by sshd as the forced command (spec AR-1§3.3).

The endpoint health check is wrapped in a module-level `_check_path_health`
helper so unit tests can stub it without fighting asyncio (AR-1§7.4.2). Error
strings are normative byte-for-byte (AR-1§3.3, AR-1§3.6, AR-1§3.9).
"""

import asyncio
import json
import os
import shlex
import sys

from pathlib import Path
from typing import NoReturn

import click

from clan_destiny.backups import config, protocol, utils, zfs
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
    # this one function (AR-1§7.4.2) instead of exercising findmnt or dobles'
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
    if cfg.ssh is None:
        # Reachable during a deploy window where this host's job set changed
        # and its config no longer carries an ssh block; fail with the
        # normative error line instead of an AssertionError traceback.
        _fail(
            "Authorization failed: this host's config has no ssh section "
            "so it cannot serve backup requests"
        )

    # 1. Parse the presented certificate (AR-1§3.2). Non-ed25519 -> ed25519 err.
    try:
        info = auth_info.parse(ssh_user_auth)
    except auth_info.InvalidAuthInfo:
        _fail(
            "Authentication failed: only ed25519 host public key are supported"
        )

    # 2. Pin the CA (AR-1§3.3 step 2).
    if info.ca_key != _ca_key_token(cfg.ssh.ca.public_key_path):
        _fail(
            "Authentication failed: certificates can only be signed "
            "by the backups CA"
        )

    # 3. Identify the caller (AR-1§3.3 step 3).
    from_fqdn = cfg.ssh.known_hosts.get(info.host_key)
    if from_fqdn is None:
        _fail(
            "Authentication failed: not matching host for the presented "
            "public key"
        )

    # 4. Decode the marker head (jobName, action) — SHARED across both backends
    # (AR-2§3.2). The marker is the first SSH_ORIGINAL_COMMAND token for both: for
    # rsync the remaining tokens are rsync's --server argv; for zfs there are
    # none (the whole request lives inside the marker).
    tokens = shlex.split(ssh_original_command)
    if not tokens:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    marker = tokens.pop(0)
    try:
        job_name, action_value = protocol.decode_head(marker)
    except ValueError:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    action = config.BackupAction(action_value)

    # 5. Resolve + authorise the job (ownership) — SHARED (AR-2§3.10 step 5).
    job = cfg.jobs_by_name.get(job_name)
    if job is None:
        _fail("Authorization failed: unknown job")
    if from_fqdn != job.local_host:
        _fail("Authorization failed: caller is not the owner of this job")
    if cfg.fqdn != job.remote_host:
        _fail("Authorization failed: this host is not the remote for this job")
    assert job.remote_path is not None

    # 6. Dispatch on job.type — the ONLY typed step (AR-2§3.10 step 6). Steps 1-5
    # are the immutable critical path; a new backend adds an authorisation arm
    # here but never its own copy of the authentication/identity steps.
    match job.type:
        case config.BackupType.RSYNC:
            # Readiness = tri-state path health: missing vs unmounted are
            # DISTINCT normative strings (destiny-core 1f00caf/2315aae). Not a
            # single boolean — the distinction must survive.
            health = _check_path_health(Path(job.remote_path))
            if health is utils.PathHealth.MISSING:
                _fail("Authorization failed: remote_path does not exist")
            if health is utils.PathHealth.NOT_MOUNTED:
                _fail("Authorization failed: remote_path is not mounted")
            try:
                argv = rsync_mod.validate_server_command(
                    tokens,
                    action=action,
                    direction=job.direction,
                    remote_path=job.remote_path,
                )
            except rsync_mod.RsyncValidationError as ex:
                _fail(f"Authorization failed: {ex}")
            # Exec rsync (AR-2§3.8); replaces the process so rsync owns the SSH stdio.
            os.execvp("rsync", argv)

        case config.BackupType.ZFS:
            # decode() returns the concrete op subtype via the discriminated
            # union (extra='forbid' makes a field foreign to the op a decode
            # error, AR-2§3.4).
            try:
                req = zfs.ZfsRequest.decode(marker)
            except ValueError:
                _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
            # Defense-in-depth (AR-2§3.10): the head (used for ownership above) and
            # the full request decode the SAME marker bytes, so they cannot
            # disagree today — assert it anyway so a future decoder split can't
            # reintroduce a direction flip.
            if req.job_name != job_name or req.action != action_value:
                _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
            # Polymorphic dispatch (AR-2§3.6): req.serve() does readiness + bootstrap
            # + build argv + exec/subprocess for its op — NO `match` on the
            # request type. It always exits (os.execvp / SystemExit), raising
            # ZfsValidationError on any authz/validation failure (mapped to
            # `_fail` — error reporting stays in the agent shell, AR-2§3.4). The
            # single source of `action` is the decoded request (the AR-1§3.5 matrix).
            serve_ctx = zfs.ServeContext(
                pinned_dataset=job.remote_path,
                server_is_sender=rsync_mod.server_has_sender(
                    config.BackupAction(req.action), job.direction
                ),
                sync_snap_prefix=cfg.zfs.sync_snap_prefix,
                retention_policy=job.zfs_retention,
            )
            try:
                req.serve(serve_ctx)
            except zfs.ZfsValidationError as ex:
                _fail(f"Authorization failed: {ex}")
            _fail("internal error: zfs op returned without exec/exit")

        case _:
            _fail("Authorization failed: unsupported job type")
