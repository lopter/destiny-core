import click
import os
import socket
import tempfile

from pathlib import Path
from typing import cast

from clan_destiny.backups import config
from clan_destiny.backups.dump.job import BackupJob


def _get_config(ctx: click.Context) -> config.Config:
    return cast(config.Config, ctx.obj)


def setup_debug_scripts(
    cfg: config.Config,
    job_name: str,
    host_fqdn: str,
) -> Path:
    job = cfg.jobs_by_name.get(job_name)
    if job is None or job.local_host != host_fqdn:
        raise ValueError(f"Job {job_name} not found on this host")

    tmp_dir = Path(tempfile.mkdtemp(suffix=job_name, prefix="backups"))
    BackupJob.from_name_and_config(job_name, cfg, tmp_dir).setup_debug_scripts()
    return tmp_dir


@click.command(
    "interactive",
    help=(
        "Render debug scripts for a backup job into a tempdir and drop into "
        "a subshell there so you can run them by hand."
    ),
)
@click.argument("job_name")
@click.pass_context
def interactive(ctx: click.Context, job_name: str) -> None:
    tmp_dir = setup_debug_scripts(_get_config(ctx), job_name, socket.getfqdn())
    click.echo(f"Debug scripts for {job_name} written to {tmp_dir}.")
    click.echo("Available: dump.sh, restore.sh. Delete the tempdir when you're done.")
    click.echo(
        "NOTE: restore.sh for rsync jobs uses --delete; it will remove files "
        "at the destination that aren't in the backup."
    )
    shell = os.environ.get("SHELL", "/bin/sh")
    os.chdir(tmp_dir)
    os.execvp(shell, [shell])
