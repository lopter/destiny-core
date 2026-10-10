# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import logging
import subprocess

from pathlib import Path

DEFAULT_CLAN_DESTINY_REPO = Path.home() / "projs/clan-destiny/wip"
DEFAULT_GITOLITE_ADMIN_REPO = Path.home() / "projs/gitolite-admin"

# Path the ssh pub key within a machine's clan var directory.
_PUBKEY_PATH = Path("openssh/ssh.id_ed25519.pub/value")

# Where the machine keys and the group live inside the gitolite-admin repo.
_KEYDIR = Path("keydir/clan-destiny-machines")
_GROUP_CONF = Path("conf/clan-destiny-machines.conf")
_GROUP_NAME = "@clan-destiny-machines"


@click.group(help="gitolite-admin operations")
def gitolite() -> None:
    pass


@gitolite.command(
    name="sync-keys",
    help="""Sync clan machine SSH keys into gitolite-admin.

clan is the source of truth: each machine publishes its SSH public key as
the `openssh/ssh.id_ed25519.pub` clan var. This command mirrors that set into
gitolite-admin so every machine gets its own gitolite identity and can pull the
clan-destiny repos without SSH agent forwarding.

It writes one `keydir/clan-destiny-machines/<machine>.pub` per machine (removing
keys for machines that no longer exist) and rewrites the `@clan-destiny-machines`
group in `conf/clan-destiny-machines.conf`, one machine per line. It then shows
the staged diff and asks before committing and pushing.""",
)
@click.option(
    "--clan-destiny-repo",
    default=DEFAULT_CLAN_DESTINY_REPO,
    show_default=True,
    type=click.Path(
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
        path_type=Path,
    ),
    help="clan-destiny checkout to read the machine SSH public keys from.",
)
@click.option(
    "--gitolite-admin-repo",
    default=DEFAULT_GITOLITE_ADMIN_REPO,
    show_default=True,
    type=click.Path(
        exists=True,
        file_okay=False,
        dir_okay=True,
        writable=True,
        path_type=Path,
    ),
    help="gitolite-admin checkout to sync the machine keys into.",
)
def sync_keys(
    clan_destiny_repo: Path,
    gitolite_admin_repo: Path,
) -> None:
    keys = _collect_clan_keys(clan_destiny_repo)
    logging.info("Found %d machine key(s) in %s", len(keys), clan_destiny_repo)
    _sync_keydir(gitolite_admin_repo, keys)
    _write_group_conf(gitolite_admin_repo, sorted(keys))
    _git(gitolite_admin_repo, "add", "-A", str(_KEYDIR), str(_GROUP_CONF))
    staged = _git(gitolite_admin_repo, "diff", "--cached", "--stat", capture=True)
    if not staged:
        logging.info("gitolite is already in sync; nothing to do.")
        return
    click.echo(_git(gitolite_admin_repo, "diff", "--cached", capture=True))
    if not click.confirm("Push these key changes to gitolite?"):
        logging.info(
            "Aborted; changes left staged in %s. Run `git -C %s reset` to undo.",
            gitolite_admin_repo,
            gitolite_admin_repo,
        )
        return
    message = "clan-destiny-machines: sync SSH keys from clan vars"
    _git(gitolite_admin_repo, "commit", "-m", message)
    _git(gitolite_admin_repo, "push")
    logging.info("Pushed machine keys to gitolite.")


def _collect_clan_keys(clan_destiny_repo: Path) -> dict[str, str]:
    """Map machine name -> SSH public key from the clan vars in the repo.

    Reads `vars/per-machine/<machine>/openssh/ssh.id_ed25519.pub/value` for each
    machine that publishes one; machines without that var are skipped."""
    per_machine = clan_destiny_repo / "vars" / "per-machine"
    keys: dict[str, str] = {}
    for value_path in sorted(per_machine.glob(f"*/{_PUBKEY_PATH}")):
        machine = value_path.relative_to(per_machine).parts[0]
        keys[machine] = value_path.read_text().strip() + "\n"
    if not keys:
        raise click.ClickException(
            f"No machine SSH public keys found under {per_machine} (matching "
            f"*/{_PUBKEY_PATH}). Is --clan-destiny-repo pointing at a "
            f"clan-destiny checkout with generated vars?"
        )
    return keys


def _sync_keydir(gitolite_admin_repo: Path, keys: dict[str, str]) -> None:
    """Write one `<machine>.pub` per machine into the keydir and remove any
    `.pub` for a machine that is no longer in the authoritative set."""
    keydir = gitolite_admin_repo / _KEYDIR
    keydir.mkdir(parents=True, exist_ok=True)
    wanted = {f"{machine}.pub" for machine in keys}
    for existing in keydir.glob("*.pub"):
        if existing.name not in wanted:
            logging.info("Removing stale key %s", existing.name)
            existing.unlink()
    for machine, pubkey in keys.items():
        dest = keydir / f"{machine}.pub"
        if not dest.exists() or dest.read_text() != pubkey:
            logging.info("Writing key for %s", machine)
            dest.write_text(pubkey)


def _write_group_conf(gitolite_admin_repo: Path, machines: list[str]) -> None:
    """Rewrite the gitolite group membership, one machine per line (matching the
    repeated-assignment style used elsewhere in gitolite.conf). Keep a single
    empty assignment when there are no machines so the group, its include, and
    the `R = @clan-destiny-machines` grant stay defined."""
    if machines:
        body = "".join(f"{_GROUP_NAME} = {machine}\n" for machine in machines)
    else:
        body = f"{_GROUP_NAME} =\n"
    (gitolite_admin_repo / _GROUP_CONF).write_text(body)


def _git(repo: Path, *args: str, capture: bool = False) -> str:
    """Run `git -C <repo> <args>`; return stdout when `capture` is set."""
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=capture,
        encoding="utf-8",
    )
    return result.stdout.strip() if capture else ""
