# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `interactive` and `interactive-issue-cert` commands (spec AR-1§4.4-AR-1§4.5).

`interactive JOB_NAME` renders standalone `dump.sh`/`restore.sh` into a temp
dir and drops into a subshell there, so `root` can drive one job by hand for
development. The scripts issue a certificate just-in-time at run time (so a
script run hours later still gets a fresh cert), reference external tools by
absolute path, and honour pre/post hook overrides via environment variables.
The per-type rendering lives in the `BackupJob` subclasses (AR-1§4.4).

The config lists every job of the fleet, not only the jobs of this host, so a
job name alone does not make a job runnable here.
`BackupJob.from_name_and_config` rejects an unknown name and a job of another
host, so both commands below reach it and report what it says. That is also
why `interactive-issue-cert` builds a job rather than read `jobs_by_name`
itself: it needs only the job type, and the constructor is the one place that
holds the rule.

`interactive-issue-cert JOB_NAME` (hidden) is the helper the rendered scripts
call to mint a certificate into a caller-provided `/run` dir.
"""

import click
import logging
import os
import shutil
import sys
import tempfile

from pathlib import Path
from typing import cast

from clan_destiny.backups import config, ssh_ca
from clan_destiny.backups.job import BackupJob

logger = logging.getLogger("backups.interactive")


def _get_config(ctx: click.Context) -> config.Config:
    return cast(config.Config, ctx.obj)


@click.command(
    "interactive",
    help=(
        "Render dump.sh/restore.sh for a backup job into a tempdir and drop "
        "into a subshell there so you can run them by hand. The job must be "
        "one this host owns."
    ),
)
@click.argument("job_name")
@click.pass_context
def interactive(ctx: click.Context, job_name: str) -> None:
    cfg = _get_config(ctx)
    config_path = Path(ctx.find_root().params["config_path"])

    # Build the job BEFORE the temp dir, so a rejected job leaves none behind.
    try:
        job = BackupJob.from_name_and_config(job_name, cfg)
    except ValueError as ex:
        click.echo(str(ex), err=True)
        sys.exit(1)

    tmp_dir = Path(tempfile.mkdtemp(suffix=job_name, prefix="backups"))
    job.render_interactive_scripts(tmp_dir, config_path=config_path)

    click.echo(f"Debug scripts for {job_name} written to {tmp_dir}.")
    click.echo(
        "Available: dump.sh, restore.sh. Delete the tempdir when you're done."
    )
    click.echo(
        "NOTE: restore.sh for rsync jobs uses --delete; it will remove files "
        "at the destination that aren't in the backup."
    )
    shell = os.environ.get("SHELL", "/bin/sh")
    os.chdir(tmp_dir)
    os.execvp(shell, [shell])


@click.command(
    "interactive-issue-cert",
    hidden=True,
    help=(
        "Mint a certificate for an rsync job into --out-dir and print its "
        "path. An implementation detail of the interactive scripts (AR-1§4.5)."
    ),
)
@click.argument("job_name")
@click.option(
    "--out-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("."),
    show_default=True,
    help="Directory (typically under /run) to write the certificate into.",
)
@click.pass_context
def interactive_issue_cert(
    ctx: click.Context,
    job_name: str,
    out_dir: Path,
) -> None:
    cfg = _get_config(ctx)
    try:
        job = BackupJob.from_name_and_config(job_name, cfg)
    except ValueError as ex:
        click.echo(str(ex), err=True)
        sys.exit(1)
    # Both SSH-transport backends (rsync, zfs) mint a cert here; only restic-b2
    # (no SSH transport) has nothing to issue.
    if job.type not in (config.BackupType.RSYNC, config.BackupType.ZFS):
        click.echo(f"Job {job_name} is not an SSH-transport (rsync/zfs) job", err=True)
        sys.exit(1)
    assert cfg.ssh is not None

    client = ssh_ca.Client(cfg.ssh)
    # issue_cert deletes its temp file on exit, so copy the signed cert to a
    # stable path inside the caller's /run dir; the script's trap owns
    # cleanup. Keep stdout to exactly the path (logs go to stderr).
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"clan-destiny-backups-{job_name}-cert.pub"
    with client.issue_cert(id=f"interactive-{job_name}") as cert:
        shutil.copy2(cert, dest)
    dest.chmod(0o600)
    click.echo(str(dest))
