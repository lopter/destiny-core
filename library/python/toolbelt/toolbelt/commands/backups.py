# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile

from importlib import resources
from pathlib import Path
from typing import Any

from . import utils

ENGINE_PATH = "ssh-backups-ca"
SIGNER_ROLE = "sshd-agent"
SIGNER_POLICY = "ssh-backups-signer"
FORCED_COMMAND = "/run/current-system/sw/bin/clan-destiny-backups sshd-agent"


def _user_runtime_dir() -> str:
    """First existing + writable tmpfs runtime dir for ephemeral secrets.

    init-ca is operator-run (non-root), so the CA private key cannot go in
    /run (root-only-writable). XDG_RUNTIME_DIR (= /run/user/$uid) is a
    user-owned mode-700 tmpfs and is the right home; /run itself only when
    we are actually root. The key still never touches persistent storage.
    """
    candidates = [
        os.environ.get("XDG_RUNTIME_DIR"),
        f"/run/user/{os.getuid()}",
    ]
    if os.getuid() == 0:
        candidates.append("/run")
    for d in candidates:
        if d and os.path.isdir(d) and os.access(d, os.W_OK):
            return d
    raise click.ClickException(
        "No writable runtime tmpfs found for the CA private key. Run "
        "init-ca inside a user login session so XDG_RUNTIME_DIR is set "
        "(the key is generated on tmpfs, never on disk)."
    )


@click.group(help="clan-destiny backups operations")
def backups() -> None:
    pass


@backups.command(
    name="init-ca",
    help="""Provision the OpenBao SSH CA for clan-destiny backups.

A one-off, operator-run command. It:

\b
1. generates an ed25519 CA keypair in a 0700 temp dir on a user runtime
   tmpfs (XDG_RUNTIME_DIR; never on disk),
2. escrows the private key in pass beside the Vault root token,
3. mounts the SSH secrets engine at ssh-backups-ca,
4. imports the CA keypair as the default issuer,
5. publishes the CA public key to the clan-destiny-backups-ca clan var,
6. creates the locked-down `sshd-agent` role (forced force-command,
   allowed_critical_options="none", no extensions),
7. writes the ssh-backups-signer policy.

It does NOT create the AppRole; that is `vault rotate-approle`. On a
partial failure it does NOT roll back: clean up the half-provisioned
ssh-backups-ca mount/role/policy by hand and re-run.

The CA private key is escrowed in pass next to the Vault root token. This
does not lower the security bar: anyone who can read the root token can
already mint any certificate; escrowing the key makes CA recovery/rotation
possible.
""",
)
@click.option(
    "--clan-vars-machine",
    default="nsrv-sfo-ashpool",
    show_default=True,
    help="Machine argument passed to `clan vars set` for the shared "
    "generators (a shared var still requires a machine on the CLI).",
)
@click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    show_default=True,
)
@click.option(
    "--vault-root-token-pass-name",
    default="io/lightsd/pki/vault/root_token",
    show_default=True,
    help="The name of the `pass` secret where the Vault root token lives.",
)
@utils.clan.ensure_root_directory
def init_ca(
    clan_vars_machine: str,
    pass_dir: str,
    vault_root_token_pass_name: str,
) -> None:
    vault_env = os.environ.copy()
    vault_env["BAO_TOKEN"] = utils.pass_store.show(vault_root_token_pass_name)

    def bao(
        *args: str,
        input: str | None = None,
        json_output: bool = True,
    ) -> dict[str, Any]:
        result = subprocess.run(
            ["bao", *args],
            env=vault_env,
            input=input,
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        if json_output and result.stdout.strip():
            return json.loads(result.stdout)
        return {}

    # Pre-flight: bail if already provisioned so a re-run never clobbers a
    # live CA.
    mounts = bao("secrets", "list", "-format=json")
    if f"{ENGINE_PATH}/" in mounts:
        logging.error(
            f"{ENGINE_PATH}/ is already mounted; refusing to clobber a live "
            f"CA. Clean it up by hand before re-running."
        )
        sys.exit(1)

    # 1. Generate the CA keypair in a 0700 RAII temp dir on a user-writable
    # runtime tmpfs (operator-run, so not /run — see _user_runtime_dir).
    tmp_dir = tempfile.mkdtemp(dir=_user_runtime_dir())
    os.chmod(tmp_dir, 0o700)
    try:
        key_path = Path(tmp_dir) / "ssh-backups-ca"
        subprocess.run(
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                "clan-destiny backups CA",
                "-f",
                str(key_path),
            ],
            check=True,
            capture_output=True,
        )
        priv_text = key_path.read_text()
        pub_text = key_path.with_suffix(".pub").read_text()

        # 2. Escrow the private key in pass.
        escrow = os.path.join(pass_dir, "ssh-backups-ca", "private-key")
        logging.info(f"Escrowing the CA private key in pass at {escrow}")
        utils.pass_store.set(escrow, priv_text)

        # 3. Mount the SSH engine.
        logging.info(f"Mounting the SSH secrets engine at {ENGINE_PATH}")
        bao(
            "secrets",
            "enable",
            f"-path={ENGINE_PATH}",
            "ssh",
            json_output=False,
        )

        # 4. Import the CA keypair as the default issuer.
        logging.info("Importing the CA keypair as the default issuer")
        bao(
            "write",
            f"{ENGINE_PATH}/config/ca",
            f"private_key=@{key_path}",
            f"public_key=@{key_path.with_suffix('.pub')}",
            json_output=False,
        )

        # 5. Publish the CA public key to clan vars.
        logging.info("Publishing the CA public key to clan vars")
        utils.clan.vars_set(
            clan_vars_machine,
            {"clan-destiny-backups-ca/ssh-public-key": pub_text},
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    # 6. Create the locked-down sshd-agent role — the heart of the lockdown
    # (AR-1§6.2 step 6, AR-1§6.3). allowed_critical_options="none" rejects any
    # caller-supplied critical option; allowed_extensions="" denies all
    # caller extensions. Do not send "*" for either.
    logging.info(f"Creating the locked-down {SIGNER_ROLE} role")
    role_config = json.dumps(
        {
            "key_type": "ca",
            "allow_user_certificates": True,
            "allow_user_key_ids": True,
            "default_user": "root",
            "allowed_users": "root",
            "ttl": "1h",
            "max_ttl": "24h",
            "default_critical_options": {"force-command": FORCED_COMMAND},
            "allowed_critical_options": "none",
            "default_extensions": {},
            "allowed_extensions": "",
        }
    )
    bao(
        "write",
        f"{ENGINE_PATH}/roles/{SIGNER_ROLE}",
        "-",
        input=role_config,
        json_output=False,
    )

    # 7. Write the signer policy from the packaged .hcl file.
    logging.info(f"Writing the {SIGNER_POLICY} policy")
    ref = resources.files("toolbelt.vault_policies") / f"{SIGNER_POLICY}.hcl"
    with resources.as_file(ref) as policy_path:
        bao(
            "policy",
            "write",
            SIGNER_POLICY,
            str(policy_path),
            json_output=False,
        )

    logging.info(
        f"Done. Create the shared AppRole next, e.g.:\n"
        f"  clan-destiny vault rotate-approle --role backups "
        f"--vault-policy {SIGNER_POLICY} "
        f"--vars-generator clan-destiny-backups-common "
        f"--machine {clan_vars_machine}"
    )
