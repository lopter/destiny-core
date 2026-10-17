# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import contextlib
import functools
import json
import logging
import os
import pexpect  # type: ignore
import subprocess
import sys
import tempfile

from importlib import resources
from pathlib import Path
from typing import Any, Optional

from . import utils

_CONFIG_POLICY_SUBDIR = Path("library/vault-policies")


@click.group(help="Hashicorp's Vault ops")
def vault() -> None:
    pass


@vault.command(
    name="rotate-ca-cert",
    help="""Set a new CA cert for vault into the clan vars of the given machine.

The CA is created using cfssl, the following clan vars are set for the given
machine and vars generator:

- clan-destiny-vault-common/tlsCaCert

While the secret `tls_ca_key` is set in pass in the directory given by
`--pass-dir`.

Note that Vault can take a certificate chain in its `tls_cert_file` listener
setting.
""",
)
@click.option("--common-name", required=True)
@click.option("--country", default=None, show_default=True)
@click.option("--location", default=None, show_default=True)
@click.option("--organization", default=None, show_default=True)
@click.option("--state", default=None, show_default=True)
@click.option("--organizational-unit", default=None, show_default=True)
@click.option(
    "--expiry",
    help="How long this certificate will be valid for (defaults to 100 years)",
    default=f"{24 * 365 * 100}h",
    show_default=True,
    required=True,
)
@click.option("--algo", default="ed25519", show_default=True, required=True)
@click.option(
    "--machine",
    help="The clan machine to use with `clan vars set`",
    required=True,
)
@click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    required=True,
    show_default=True,
)
@utils.clan.ensure_root_directory
def rotate_ca_cert(
    common_name: str,
    country: str | None,
    location: str | None,
    organization: str | None,
    state: str | None,
    organizational_unit: str | None,
    expiry: str,
    algo: str,
    machine: str,
    pass_dir: str,
) -> None:
    def clean_attrs(d: dict[str, str | None]) -> dict[str, str]:
        return {k: v for k, v in d.items() if v is not None}

    csr: dict[str, Any] = {
        "CN": common_name,
        "names": [
            clean_attrs(
                {
                    "C": country,
                    "L": location,
                    "O": organization,
                    "OU": organizational_unit,
                    "ST": state,
                }
            ),
        ],
        "key": {
            "algo": algo,
        },
        "ca": {"expiry": expiry},
    }

    logging.info("Calling cfssl to generate a CA")
    genkey = subprocess.run(
        ["cfssl", "genkey", "-initca=true", "-"],
        check=True,
        input=json.dumps(csr),
        encoding="utf-8",
        capture_output=True,
    )
    ca = json.loads(genkey.stdout)

    utils.clan.vars_set(machine, {"clan-destiny-vault-common/tlsCaCert": ca["cert"]})

    name = "tls_ca_key"
    dest = os.path.join(pass_dir, name)
    logging.info(f"Saving TLS CA key in pass with name {dest}")
    utils.pass_store.set(dest, ca["key"])

    logging.info(
        "Successfully rotated Vault CA Cert, "
        "please call `vault rotate-server-cert` next"
    )


@vault.command(
    name="rotate-server-cert",
    help="""Set a new server cert into the clan vars of the given machine.

The given vars are set:

- clan-destiny-vault/tlsCertChain
- clan-destiny-vault/tlsKey

The TLS CA cert is read from `clan-destiny-vault-common/tlsCaCert` while the
TLS CA key is read from the secret `tls_ca_key` in the directory given by
`--pass-dir`.
""",
)
@click.option("--common-name", required=True)
@click.option("--country", default=None, show_default=True)
@click.option("--location", default=None, show_default=True)
@click.option("--organization", default=None, show_default=True)
@click.option("--state", default=None, show_default=True)
@click.option("--organizational-unit", default=None, show_default=True)
@click.option(
    "--expiry",
    help="How long this certificate will be valid for (defaults to 100 years)",
    default=f"{24 * 365 * 100}h",
    show_default=True,
    required=True,
)
@click.option("--algo", default="ed25519", show_default=True, required=True)
@click.option("--machine", required=True)
@click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    required=True,
    show_default=True,
)
@utils.clan.ensure_root_directory
def rotate_server_cert(
    common_name: str,
    country: Optional[str],
    location: Optional[str],
    organization: Optional[str],
    state: Optional[str],
    organizational_unit: Optional[str],
    expiry: str,
    algo: str,
    machine: str,
    pass_dir: str,
) -> None:
    name = "clan-destiny-vault-common/tlsCaCert"
    ca_cert = utils.clan.vars_get(machine, [name])[name]
    ca_key = utils.pass_store.show(os.path.join(pass_dir, "tls_ca_key"))

    cert_profile_name = "vault-server"
    cfssl_config = {
        "signing": {
            "default": {"expiry": expiry},
            "profiles": {
                cert_profile_name: {
                    "expiry": expiry,
                    "usages": [
                        "digital signature",
                        "key encipherment",
                        "server auth",
                    ],
                },
            },
        }
    }

    def clean_attrs(d):
        return {k: v for k, v in d.items() if v is not None}

    csr: dict[str, Any] = {
        "CN": common_name,
        "hosts": [
            common_name,
        ],
        "names": [
            clean_attrs(
                {
                    "C": country,
                    "L": location,
                    "O": organization,
                    "OU": organizational_unit,
                    "ST": state,
                }
            ),
        ],
        "key": {
            "algo": algo,
            # for reference:
            # "algo": "ecdsa", "size": 384
        },
    }

    tmp_dir = tempfile.TemporaryDirectory(suffix="clan-destiny-toolbelt")
    with tmp_dir:
        tmp_path = Path(tmp_dir.name)

        ca_path = tmp_path / "cert.pem"
        ca_path.write_text(ca_cert, encoding="utf-8")

        ca_key_path = tmp_path / "key.pem"
        ca_key_path.write_text(ca_key, encoding="utf-8")

        cfssl_config_path = tmp_path / "config.json"
        with cfssl_config_path.open("w") as fp:
            json.dump(cfssl_config, fp)

        logging.info(f"Calling cfssl to issue a certificate for {common_name}")
        gencert = subprocess.run(
            [
                "cfssl",
                "gencert",
                "-ca",
                str(ca_path),
                "-ca-key",
                str(ca_key_path),
                "-config",
                cfssl_config_path,
                "-profile",
                cert_profile_name,
                "-",
            ],
            check=True,
            input=json.dumps(csr),
            encoding="utf-8",
            capture_output=True,
        )
        cert = json.loads(gencert.stdout)

    tls_cert_chain = f"{cert['cert'].strip()}\n{ca_cert}\n"
    secrets = {
        "clan-destiny-vault/tlsKey": cert["key"],
        "clan-destiny-vault/tlsCertChain": tls_cert_chain,
    }
    utils.clan.vars_set(machine, secrets)


@vault.command(
    name="init",
    help="""Execute vault operator init, unseal vault, and enable KV v2.

This will upsert the secrets `root_token` and `unseal_key` in the given pass
directory.
""",
)
@click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    required=True,
    show_default=True,
)
def init(pass_dir: str) -> None:
    cmd = ["bao", "operator", "init", "-status"]
    logging.info(
        f"Calling `{', '.join(cmd)}' to check if vault is already initialized."
    )
    vault_init = subprocess.run(cmd)
    if vault_init.returncode == 0:
        logging.error("Vault is already initialized")
        sys.exit(1)
    if vault_init.returncode == 1:
        logging.error("Vault returned an error:")
        logging.error(vault_init.stdout)
        sys.exit(1)
    assert vault_init.returncode == 2

    vault_init = subprocess.run(
        [
            "bao",
            "operator",
            "init",
            "-format=json",
            "-key-shares=1",
            "-key-threshold=1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    secrets = json.loads(vault_init.stdout)
    unseal_key = secrets["unseal_keys_b64"][0]
    root_token = secrets["root_token"]

    for name, secret in (
        ("unseal_key", unseal_key),
        ("root_token", root_token),
    ):
        utils.pass_store.set(os.path.join(pass_dir, name), secret)

    _unseal(unseal_key)

    logging.info("Enabling the KV v2 secrets engine at kv/")
    vault_env = os.environ.copy()
    vault_env["BAO_TOKEN"] = root_token
    cmd = ["bao", "secrets", "enable", "-version=2", "kv"]
    subprocess.run(cmd, env=vault_env, check=True)


@vault.command(
    name="unseal",
    help="Unseal vault using a key stored in pass",
)
@click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    required=True,
    show_default=True,
)
def unseal(pass_dir: str) -> None:
    _unseal(utils.pass_store.show(os.path.join(pass_dir, "unseal_key")))


def _unseal(unseal_key: str) -> None:
    logging.info("Unsealing vault")
    vault = pexpect.spawn("bao operator unseal")
    vault.expect("Unseal Key")
    vault.sendline(unseal_key)
    vault.wait()
    vault.close()
    if vault.exitstatus != 0:
        logging.error(f"vault operator unseal failed with status {vault.status}")
        sys.exit(1)


def _complete_policy_name(
    ctx: click.Context,
    param: click.Parameter,
    incomplete: str,
) -> list[str]:
    """Shell completion for --vault-policy.

    Completion runs before the group callback, so `ctx.obj` is not populated
    yet and the destiny-config build output is read straight from the
    environment. A `--destiny-config-out` passed on the command line is
    therefore not reflected here, but the wrapped `clan-destiny` sets the env
    var, which is how the tool is normally invoked.
    """
    config_out = os.environ.get("DESTINY_CONFIG_OUT")
    names = _available_policy_names(
        Path(config_out) if config_out else None,
    )
    return [name for name in names if name.startswith(incomplete)]


@vault.command(
    name="rotate-approle",
    help="""Replace the given AppRole credentials.

The following clan vars will be set for the given machine and var generator:

- `vaultRoleId`;
- `vaultSecretId`.
""",
)
@click.option(
    "--vault-policy",
    help=(
        "Which policy to attach, by name (an .hcl file stem). Resolved from "
        "the policies packaged with this tool first, then from "
        f"{_CONFIG_POLICY_SUBDIR}/ under --destiny-config-out. Defaults to "
        "the policy named like --role. The policy NAME is decoupled from the "
        "AppRole name, so e.g. `--role backups --vault-policy "
        "ssh-backups-signer`."
    ),
    shell_complete=_complete_policy_name,
)
@click.option(
    "--vault-policy-path",
    help=(
        "Escape hatch: attach an arbitrary out-of-tree policy .hcl from the "
        "filesystem instead of a packaged one. Mutually exclusive with "
        "--vault-policy; the policy NAME is the file stem."
    ),
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--vault-root-token-pass-name",
    help="The name of the `pass' secret where your Vault root token is stored",
    default="io/lightsd/pki/vault/root_token",
    show_default=True,
)
@click.option("--role", help="AppRole name to rotate", required=True)
@click.option(
    "--machine",
    help="The clan machine to use with `clan vars set`",
    required=True,
)
@click.option(
    "--vars-generator",
    help=(
        "The name of the clan vars generator where `vaultRoleId` "
        "and `vaultSecretId` for this AppRole will be set"
    ),
    required=True,
)
@click.pass_context
@utils.clan.ensure_root_directory
def rotate_approle(
    ctx: click.Context,
    role: str,
    vault_root_token_pass_name: str,
    vault_policy: Optional[str],
    vault_policy_path: Optional[Path],
    machine: str,
    vars_generator: str,
) -> None:
    if vault_policy is not None and vault_policy_path is not None:
        raise click.UsageError(
            "--vault-policy and --vault-policy-path are mutually exclusive."
        )

    vault_env = os.environ.copy()
    vault_env["BAO_TOKEN"] = utils.pass_store.show(vault_root_token_pass_name)
    vault_call = functools.partial(
        subprocess.run,
        check=True,
        env=vault_env,
        encoding="utf-8",
    )

    vault_approle_path = f"auth/approle/role/{role}"
    destiny_config_out = ctx.obj["destiny_config_out"]

    # Resolve the policy file (its NAME is the file stem, decoupled from the
    # AppRole name so e.g. role `backups` carries policy `ssh-backups-signer`;
    # AR-1§6.4, AR-1§6.5). --vault-policy-path is an out-of-tree escape hatch;
    # else the name comes from --vault-policy or, by default, from --role, and
    # `_resolve_policy_path` looks it up in this package and then in the
    # deployment's own destiny-config build output.
    with contextlib.ExitStack() as stack:
        if vault_policy_path is not None:
            policy_path = vault_policy_path
        else:
            policy_path = _resolve_policy_path(
                policy_name=vault_policy if vault_policy else role,
                destiny_config_out=destiny_config_out,
                stack=stack,
            )

        vault_policy_name = policy_path.stem

        auth_methods = json.loads(
            vault_call(
                ["bao", "auth", "list", "-format=json"],
                capture_output=True,
            ).stdout
        )
        if "approle/" not in auth_methods:
            logging.info("Enabling the approle auth method at approle/")
            vault_call(["bao", "auth", "enable", "approle"])

        logging.info(f"Making vault calls to create AppRole {role}")

        vault_call(
            [
                "bao",
                "write",
                vault_approle_path,
                f"token_policies={vault_policy_name}",
                "token_ttl=1h",
                "token_max_ttl=4h",
            ]
        )

        cmd = ["bao", "read", "-format=json", f"{vault_approle_path}/role-id"]
        create_role_id = vault_call(cmd, capture_output=True)
        role_id = json.loads(create_role_id.stdout)["data"]["role_id"]

        cmd = [
            "bao",
            "write",
            "-force",
            "-format=json",
            f"{vault_approle_path}/secret-id",
        ]
        create_secret_id = vault_call(cmd, capture_output=True)
        secret_id = json.loads(create_secret_id.stdout)["data"]["secret_id"]

        vars = {
            f"{vars_generator}/vaultRoleId": role_id,
            f"{vars_generator}/vaultSecretId": secret_id,
        }
        utils.clan.vars_set(machine, vars)

        logging.info(f"Writing vault policy {vault_policy_name}")
        cmd = ["bao", "policy", "write", vault_policy_name, str(policy_path)]
        vault_call(cmd)

    logging.info("All done")


def _resolve_policy_path(
    policy_name: str,
    destiny_config_out: Path | None,
    stack: contextlib.ExitStack,
) -> Path:
    """Return the path of the .hcl for `policy_name`.

    Packaged policies win over deployment-specific ones, so a deployment
    cannot silently shadow one of this package's names. `stack` owns the
    lifetime of a packaged policy that has to be extracted from a zip import.
    """
    if policy_name in _packaged_policy_names():
        policies = resources.files("toolbelt.vault_policies")
        ref = policies / f"{policy_name}.hcl"
        return stack.enter_context(resources.as_file(ref))

    if destiny_config_out is not None:
        policy_dir = destiny_config_out / _CONFIG_POLICY_SUBDIR
        config_policy = policy_dir / f"{policy_name}.hcl"
        if config_policy.is_file():
            return config_policy

    hint = ""
    if destiny_config_out is None:
        hint = (
            " Deployment-specific policies are only visible once "
            "`--destiny-config-out` or the `DESTINY_CONFIG_OUT` env var is "
            "set; the wrapped `clan-destiny` from your NixOS / home-manager "
            "profile sets it for you."
        )
    raise click.UsageError(
        f"No vault policy named {policy_name!r}: looked for "
        f"toolbelt/vault_policies/{policy_name}.hcl in this package, and for "
        f"{_CONFIG_POLICY_SUBDIR}/{policy_name}.hcl under the destiny-config "
        f"build output. Pass --vault-policy with one of: "
        f"{', '.join(_available_policy_names(destiny_config_out))}; or "
        f"--vault-policy-path to point at a file outside both."
        f"{hint}"
    )


def _available_policy_names(destiny_config_out: Path | None) -> list[str]:
    """Every name `--vault-policy` accepts: the packaged policies plus the
    deployment-specific ones."""
    return sorted(
        set(_packaged_policy_names())
        | set(_config_policy_names(destiny_config_out))
    )


def _packaged_policy_names() -> list[str]:
    """The stems of the .hcl policies shipped under toolbelt.vault_policies
    (AR-1§6.5). These are the site-independent ones."""
    return sorted(
        entry.name[:-len(".hcl")]
        for entry in resources.files("toolbelt.vault_policies").iterdir()
        if entry.name.endswith(".hcl")
    )


def _config_policy_names(destiny_config_out: Path | None) -> list[str]:
    """The stems of the .hcl policies the deployment ships in its own
    destiny-config build output. Empty when that output is not in reach, so a
    missing --destiny-config-out narrows the choices rather than failing."""
    if destiny_config_out is None:
        return []
    policy_dir = destiny_config_out / _CONFIG_POLICY_SUBDIR
    if not policy_dir.is_dir():
        return []
    return sorted(
        entry.name[:-len(".hcl")]
        for entry in policy_dir.iterdir()
        if entry.name.endswith(".hcl")
    )
