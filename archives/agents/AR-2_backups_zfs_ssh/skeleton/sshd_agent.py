# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton: the sshd-agent dispatch (spec §3.10).

Steps 1-5 (parse cert, pin CA, identify caller, decode head, ownership) are the
IMMUTABLE shared critical path — identical to command.py:65-116 at destiny-core
6464929. Step 6 is the only place a backend's mechanics live: it dispatches on
job.type. A new backend may add an authorisation+validation arm; it may NEVER get
its own copy of steps 1-5. Error strings are normative byte-for-byte (§3.9).

The ZFS arm dispatches POLYMORPHICALLY via `req.serve(ctx)` — no `match` on the
request type. It serves four ops; `retention` is a bounded, server-computed GFS
prune that runs as subprocesses, not exec (§2.7, the §3.8 carve-out). `recv` is
append-only (no `-F`) and served only for dump, so restore-pull cannot force-write a
peer. Readiness is op-aware so a first-ever backup can bootstrap a not-yet-existing
dataset (§3.3). `server_is_sender` is derived from the FULLY decoded request's
action — the single source of `action`.

rsync readiness uses the tri-state `_check_path_health` (MISSING vs NOT_MOUNTED are
distinct normative strings — destiny-core `1f00caf`/`2315aae`), not a single
boolean. The head (used for ownership) and the full request are decoded from the
same marker bytes; an explicit agreement check makes a future divergence impossible
to slip through. The ZFS arm then dispatches POLYMORPHICALLY: it builds a
`zfs.ServeContext` and calls `req.serve(ctx)` — there is no `match` on the request
type. Each op's readiness, bootstrap, argv construction, exec/subprocess, retention,
and the received_at stamp live on its request class in `zfs.py`
(`serve`/`_build_argv`) and the helpers there (`run_retention`, `run_recv_and_stamp`,
`dataset_exists`/`parent_exists`); the agent only maps the `ZfsValidationError` they
raise to `_fail` — error reporting stays in the agent shell (the §3.4 domain split).

Definitions are ordered caller-before-callee (step-down): the `sshd_agent`
command first, its helpers below.
"""

import os
import shlex

from pathlib import Path
from typing import NoReturn

import click

from clan_destiny.backups import config
from clan_destiny.backups import rsync
from clan_destiny.backups import utils
from clan_destiny.backups import zfs
from . import auth_info


@click.command(name="sshd-agent")
@click.option("--ssh-client", envvar="SSH_CLIENT", required=True)
@click.option("--ssh-connection", envvar="SSH_CONNECTION", required=True)
@click.option("--ssh-user-auth", envvar="SSH_USER_AUTH", required=True,
              type=click.Path(exists=True, readable=True, path_type=Path))
@click.option("--ssh-original-command", envvar="SSH_ORIGINAL_COMMAND", required=True)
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

    # 1-3. Parse cert, pin CA, identify caller — SHARED, unchanged
    # (command.py:75-96).
    try:
        info = auth_info.parse(ssh_user_auth)
    except auth_info.InvalidAuthInfo:
        _fail("Authentication failed: only ed25519 host public key are supported")
    if info.ca_key != _ca_key_token(cfg.ssh.ca.public_key_path):
        _fail("Authentication failed: certificates can only be signed "
              "by the backups CA")
    from_fqdn = cfg.ssh.known_hosts.get(info.host_key)
    if from_fqdn is None:
        _fail("Authentication failed: not matching host for the presented "
              "public key")

    # 4. Decode the marker head (jobName, action) — SHARED. The marker is the
    # first SSH_ORIGINAL_COMMAND token for both backends (§3.2). For rsync the
    # remaining tokens are rsync's --server argv; for zfs there are none (the
    # whole request is inside the marker).
    tokens = shlex.split(ssh_original_command)
    if not tokens:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    marker = tokens.pop(0)

    # 5. Resolve + authorise the job (ownership) — SHARED (command.py:109-119).
    try:
        job_name, action_value = _decode_head(marker)
    except ValueError:
        _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
    action = config.BackupAction(action_value)
    job = cfg.jobs_by_name.get(job_name)
    if job is None:
        _fail("Authorization failed: unknown job")
    if from_fqdn != job.local_host:
        _fail("Authorization failed: caller is not the owner of this job")
    if cfg.fqdn != job.remote_host:
        _fail("Authorization failed: this host is not the remote for this job")
    assert job.remote_path is not None

    # 6. Dispatch on job.type — the ONLY typed step.
    match job.type:
        case config.BackupType.RSYNC:
            # Readiness = tri-state path health: missing vs unmounted are DISTINCT
            # normative strings (destiny-core 1f00caf/2315aae), command.py:117-127.
            # Not a single boolean — the distinction must survive.
            health = _check_path_health(Path(job.remote_path))
            if health is utils.PathHealth.MISSING:
                _fail("Authorization failed: remote_path does not exist")
            if health is utils.PathHealth.NOT_MOUNTED:
                _fail("Authorization failed: remote_path is not mounted")
            try:
                argv = rsync.validate_server_command(
                    tokens, action=action, direction=job.direction,
                    remote_path=job.remote_path)
            except rsync.RsyncValidationError as ex:
                _fail(f"Authorization failed: {ex}")
            os.execvp("rsync", argv)

        case config.BackupType.ZFS:
            # decode() returns the concrete op subtype via the discriminated union
            # (extra='forbid' makes a field foreign to the op a decode error, §3.4).
            try:
                req = zfs.ZfsRequest.decode(marker)
            except ValueError:
                _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
            # Defense-in-depth (§3.10): the head (used for ownership above) and the
            # full request decode the SAME marker bytes, so they cannot disagree
            # today — assert it anyway so a future decoder split can't flip direction.
            if req.job_name != job_name or req.action != action_value:
                _fail("Could not decode request from `SSH_ORIGINAL_COMMAND`")
            # Polymorphic dispatch (§3.6): req.serve() does readiness + bootstrap +
            # build argv + exec/subprocess for its op — NO `match` on the request
            # type. It always exits (os.execvp / SystemExit), raising
            # ZfsValidationError on any authz/validation failure (which we map to
            # `_fail` — error reporting stays in the agent shell, §3.4). The single
            # source of `action` is the decoded request (the AR-1§3.5 matrix below).
            serve_ctx = zfs.ServeContext(
                pinned_dataset=job.remote_path,
                server_is_sender=rsync.server_has_sender(
                    config.BackupAction(req.action), job.direction),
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


# ---- helpers (defined after their caller, the step-down rule) ------------


def _fail(message: str) -> NoReturn: ...  # unchanged (command.py:25-31)
def _check_path_health(path: Path) -> "utils.PathHealth": ...  # unchanged (command.py:34-38)
def _ca_key_token(public_key_path: str) -> str: ...  # unchanged (command.py:41-49)


def _decode_head(marker: str) -> tuple[str, str]:
    """Decode only {jobName, action} from a marker, for either backend. The
    rsync decoder already does exactly this (rsync.py:48-62); reuse/relocate it
    to a shared leaf module so both rsync.py and zfs.py import it."""
    ...
