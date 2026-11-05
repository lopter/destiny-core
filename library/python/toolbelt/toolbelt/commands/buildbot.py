# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Issue the certificate authorities and the certificates of the CI fleet,
and repair the signatures of a zone receiver by hand.

The buildbot authority (Ed25519) signs the certificate of the worker
listener of the master. The nix-grpc-store authority (ECDSA P-256) signs the
certificates of the store copy link. Do not use the nix-grpc-store authority
for a different purpose: `--client-ca` of nix-grpc-store-daemon accepts all the
certificates that it signs.
"""

import json
import logging
import subprocess
import sys
from pathlib import Path

import click

from . import utils

#: The `pass` directories of the authority keys. They are not clan vars,
#: because no machine needs them.
PASS_DIR_BUILDBOT = "net/clan-destiny/pki/buildbot"
PASS_DIR_NIX_GRPC_STORE = "net/clan-destiny/pki/nix-grpc-store"

PASS_NAME_CA_KEY = "tls_ca_key"

VAR_BUILDBOT_CA_CERT = "clan-destiny-buildbot-common/pbTlsCaCert"
VAR_BUILDBOT_CERT_CHAIN = "clan-destiny-buildbot-master/pbTlsCertChain"
VAR_BUILDBOT_KEY = "clan-destiny-buildbot-master/pbTlsKey"

VAR_NIX_GRPC_STORE_CA_CERT = "clan-destiny-nix-grpc-store-common/tlsCaCert"
VAR_NIX_GRPC_STORE_CERT = "clan-destiny-nix-grpc-store/tlsCert"
VAR_NIX_GRPC_STORE_KEY = "clan-destiny-nix-grpc-store/tlsKey"

#: One hundred years. An operator rotates the authorities when necessary,
#: and an expiry date would stop the CI fleet without warning.
DEFAULT_EXPIRY = f"{24 * 365 * 100}h"

#: The policy of the deploy agent, which clan-destiny installs on each host
#: that runs the agent. Its integrity keys decide which signatures count.
DEFAULT_DEPLOY_AGENT_POLICY = Path("/etc/clan-destiny/deploy-agent.json")

#: The binary cache that carries the copies of this host to a receiver,
#: in the home directory on each side.
REPAIR_CACHE_NAME = "clan-destiny-repair"

#: The ssh connections of `copy-sigs` to the receiver. With one, each path
#: takes two round trips in turn, which is minutes across zones.
REPAIR_SSH_CONNECTIONS = 16

_ALGO_ED25519 = "ed25519"
_ALGO_ECDSA = "ecdsa"
_ECDSA_SIZE = 256


@click.group(
    help="Certificates and repairs for the continuous integration fleet"
)
def buildbot() -> None:
    pass


def _name_options(command: click.decorators.FC) -> click.decorators.FC:
    """Add the options of the X.509 subject fields to `command`."""
    for option in (
        click.option("--country", default=None, show_default=True),
        click.option("--location", default=None, show_default=True),
        click.option("--organization", default=None, show_default=True),
        click.option("--state", default=None, show_default=True),
        click.option("--organizational-unit", default=None, show_default=True),
    ):
        command = option(command)
    return command


@buildbot.command(
    name="rotate-ca-cert",
    help="""Issue the buildbot certificate authority.

The certificate goes to the clan var
`clan-destiny-buildbot-common/pbTlsCaCert`. Each worker uses it as the
only trust root. The private key goes to `pass`, in `--pass-dir`.

Run `rotate-server-cert` next.""",
)
@click.option("--common-name", required=True)
@_name_options
@click.option(
    "--expiry",
    default=DEFAULT_EXPIRY,
    show_default=True,
    required=True,
    help="How long the authority is valid for.",
)
@click.option(
    "--machine",
    required=True,
    help="The clan machine to run `clan vars set` against.",
)
@click.option(
    "--pass-dir",
    default=PASS_DIR_BUILDBOT,
    show_default=True,
    required=True,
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
    machine: str,
    pass_dir: str,
) -> None:
    _rotate_ca(
        common_name=common_name,
        names=_names(
            country=country,
            location=location,
            organization=organization,
            state=state,
            organizational_unit=organizational_unit,
        ),
        expiry=expiry,
        algo=_ALGO_ED25519,
        size=None,
        machine=machine,
        pass_dir=pass_dir,
        var_ca_cert=VAR_BUILDBOT_CA_CERT,
        next_command="buildbot rotate-server-cert",
    )


@buildbot.command(
    name="rotate-server-cert",
    help="""Issue the certificate of the worker listener of the master.

Sets `clan-destiny-buildbot-master/pbTlsCertChain` and `pbTlsKey`. The
certificate contains the chain to the authority, because the listener
reads one file.

The common name must be the name that the workers connect to.""",
)
@click.option("--common-name", required=True)
@_name_options
@click.option(
    "--expiry", default=DEFAULT_EXPIRY, show_default=True, required=True
)
@click.option("--machine", required=True)
@click.option(
    "--pass-dir",
    default=PASS_DIR_BUILDBOT,
    show_default=True,
    required=True,
)
@utils.clan.ensure_root_directory
def rotate_server_cert(
    common_name: str,
    country: str | None,
    location: str | None,
    organization: str | None,
    state: str | None,
    organizational_unit: str | None,
    expiry: str,
    machine: str,
    pass_dir: str,
) -> None:
    _rotate_leaf(
        common_name=common_name,
        names=_names(
            country=country,
            location=location,
            organization=organization,
            state=state,
            organizational_unit=organizational_unit,
        ),
        expiry=expiry,
        algo=_ALGO_ED25519,
        size=None,
        machine=machine,
        pass_dir=pass_dir,
        var_ca_cert=VAR_BUILDBOT_CA_CERT,
        var_cert=VAR_BUILDBOT_CERT_CHAIN,
        var_key=VAR_BUILDBOT_KEY,
        profile="buildbot-server",
        usages=["digital signature", "key encipherment", "server auth"],
        chain=True,
    )


@buildbot.command(
    name="rotate-grpc-ca-cert",
    help="""Issue the nix-grpc-store certificate authority.

Do not use this authority for a different purpose. `--client-ca` accepts
all the certificates that it signs.

The key is ECDSA P-256, because the gRPC TLS stack of nix-grpc-store-store is
tested only with RSA and ECDSA.""",
)
@click.option("--common-name", required=True)
@_name_options
@click.option(
    "--expiry", default=DEFAULT_EXPIRY, show_default=True, required=True
)
@click.option("--machine", required=True)
@click.option(
    "--pass-dir",
    default=PASS_DIR_NIX_GRPC_STORE,
    show_default=True,
    required=True,
)
@utils.clan.ensure_root_directory
def rotate_grpc_ca_cert(
    common_name: str,
    country: str | None,
    location: str | None,
    organization: str | None,
    state: str | None,
    organizational_unit: str | None,
    expiry: str,
    machine: str,
    pass_dir: str,
) -> None:
    _rotate_ca(
        common_name=common_name,
        names=_names(
            country=country,
            location=location,
            organization=organization,
            state=state,
            organizational_unit=organizational_unit,
        ),
        expiry=expiry,
        algo=_ALGO_ECDSA,
        size=_ECDSA_SIZE,
        machine=machine,
        pass_dir=pass_dir,
        var_ca_cert=VAR_NIX_GRPC_STORE_CA_CERT,
        next_command="buildbot rotate-grpc-cert",
    )


@buildbot.command(
    name="rotate-grpc-cert",
    help="""Issue the certificate of one peer of the store copy link.

Run this command one time for each peer. A receiver needs server
authentication, and the builder needs client authentication. The access
rule of a receiver matches the common name, thus use the name of the
rule, not the host name.

Sets `clan-destiny-nix-grpc-store/tlsCert` and `tlsKey` on the machine.""",
)
@click.option("--common-name", required=True)
@_name_options
@click.option(
    "--expiry", default=DEFAULT_EXPIRY, show_default=True, required=True
)
@click.option("--machine", required=True)
@click.option(
    "--usage",
    type=click.Choice(["server", "client", "both"]),
    default="both",
    show_default=True,
    help=(
        "Which authentication the certificate is valid for. A receiver "
        "needs `server`, the builder `client`."
    ),
)
@click.option(
    "--pass-dir",
    default=PASS_DIR_NIX_GRPC_STORE,
    show_default=True,
    required=True,
)
@utils.clan.ensure_root_directory
def rotate_grpc_cert(
    common_name: str,
    country: str | None,
    location: str | None,
    organization: str | None,
    state: str | None,
    organizational_unit: str | None,
    expiry: str,
    machine: str,
    usage: str,
    pass_dir: str,
) -> None:
    usages = ["digital signature", "key encipherment"]
    if usage in ("server", "both"):
        usages.append("server auth")
    if usage in ("client", "both"):
        usages.append("client auth")
    _rotate_leaf(
        common_name=common_name,
        names=_names(
            country=country,
            location=location,
            organization=organization,
            state=state,
            organizational_unit=organizational_unit,
        ),
        expiry=expiry,
        algo=_ALGO_ECDSA,
        size=_ECDSA_SIZE,
        machine=machine,
        pass_dir=pass_dir,
        var_ca_cert=VAR_NIX_GRPC_STORE_CA_CERT,
        var_cert=VAR_NIX_GRPC_STORE_CERT,
        var_key=VAR_NIX_GRPC_STORE_KEY,
        profile="nix-grpc-store-peer",
        usages=usages,
        chain=False,
    )


@buildbot.command(
    name="repair-signatures",
    help="""Add the signatures of this store to the copies of a receiver.

A receiver keeps its own copy of a path that it already had before the
copy, possibly without a signature, and refuses the closures that contain
it. Run this on the build host, as an administrator who can ssh as root to
the receiver, when a pipeline wrote a `repair` log. Then rebuild the
build.

The command goes through root on the receiver, not through the deploy
agent. Only a signature by a key of the integrity set of the deploy agent
policy counts. A path that keeps no such signature has a copy on the
receiver that differs from the copy of this host: the command then prints
how to replace it.""",
)
@click.option(
    "--receiver",
    required=True,
    help="The ssh host name of the receiver, as root logs in to it.",
)
@click.option(
    "--toplevel",
    required=True,
    help="The system closure that the receiver refuses.",
)
@click.option(
    "--policy",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=DEFAULT_DEPLOY_AGENT_POLICY,
    show_default=True,
    help="The deploy agent policy of this host, for its integrity keys.",
)
def repair_signatures(receiver: str, toplevel: str, policy: Path) -> None:
    key_names = _integrity_key_names(policy)
    unsigned = _unsigned_paths(
        receiver=receiver, toplevel=toplevel, key_names=key_names
    )
    if not unsigned:
        logging.info(
            "Nothing to repair: each input-addressed path of the closure has "
            f"a signature by an integrity key on {receiver}"
        )
        return
    logging.info(
        f"Copying the signatures of {len(unsigned)} paths to {receiver}"
    )
    copy_sigs = subprocess.run(
        [
            "nix",
            "store",
            "copy-sigs",
            "--store",
            f"ssh-ng://root@{receiver}"
            f"?max-connections={REPAIR_SSH_CONNECTIONS}",
            "--substituter",
            "daemon",
            "--stdin",
        ],
        input="".join(f"{path}\n" for path in unsigned),
        encoding="utf-8",
        check=False,
    )
    if copy_sigs.returncode != 0:
        raise click.ClickException(
            f"nix store copy-sigs failed with status {copy_sigs.returncode}; "
            "its error is above"
        )
    remaining = _unsigned_paths(
        receiver=receiver, toplevel=toplevel, key_names=key_names
    )
    if remaining:
        for path in remaining:
            logging.error(f"No integrity signature on {receiver}: {path}")
        logging.error(_replace_instructions(receiver, remaining))
        sys.exit(1)
    logging.info(f"Done; rebuild the build that refused {toplevel}")


def _rotate_ca(
    *,
    common_name: str,
    names: dict[str, str | None],
    expiry: str,
    algo: str,
    size: int | None,
    machine: str,
    pass_dir: str,
    var_ca_cert: str,
    next_command: str,
) -> None:
    logging.info(f"Calling cfssl to generate a {algo} CA")
    authority = utils.cfssl.genkey(
        csr=utils.cfssl.certificate_signing_request(
            common_name=common_name,
            algo=algo,
            size=size,
            expiry=expiry,
            names=names,
        )
    )
    utils.clan.vars_set(machine, {var_ca_cert: authority["cert"]})
    destination = f"{pass_dir}/{PASS_NAME_CA_KEY}"
    logging.info(f"Saving the CA key in pass as {destination}")
    utils.pass_store.set(destination, authority["key"])
    logging.info(f"Done; run `clan-destiny {next_command}` next")


def _rotate_leaf(
    *,
    common_name: str,
    names: dict[str, str | None],
    expiry: str,
    algo: str,
    size: int | None,
    machine: str,
    pass_dir: str,
    var_ca_cert: str,
    var_cert: str,
    var_key: str,
    profile: str,
    usages: list[str],
    chain: bool,
) -> None:
    ca_cert = utils.clan.vars_get(machine, [var_ca_cert])[var_ca_cert]
    ca_key = utils.pass_store.show(f"{pass_dir}/{PASS_NAME_CA_KEY}")

    logging.info(f"Calling cfssl to issue a certificate for {common_name}")
    leaf = utils.cfssl.gencert(
        csr=utils.cfssl.certificate_signing_request(
            common_name=common_name,
            algo=algo,
            size=size,
            hosts=[common_name],
            names=names,
        ),
        ca_cert=ca_cert,
        ca_key=ca_key,
        profile=profile,
        expiry=expiry,
        usages=usages,
    )
    certificate = leaf["cert"].strip()
    if chain:
        # The listener reads one file, thus the file contains the authority.
        certificate = f"{certificate}\n{ca_cert.strip()}\n"
    utils.clan.vars_set(machine, {var_cert: certificate, var_key: leaf["key"]})


def _names(
    *,
    country: str | None,
    location: str | None,
    organization: str | None,
    state: str | None,
    organizational_unit: str | None,
) -> dict[str, str | None]:
    return {
        "C": country,
        "L": location,
        "O": organization,
        "OU": organizational_unit,
        "ST": state,
    }


def _integrity_key_names(policy: Path) -> frozenset[str]:
    """Return the names of the integrity keys of a deploy agent policy.

    Raises:
        click.ClickException: The policy is not valid JSON, or it has no
            integrity keys.
    """
    try:
        keys = json.loads(policy.read_text()).get("integrityKeys")
    except (OSError, ValueError, AttributeError) as ex:
        raise click.ClickException(
            f"{policy} is not a deploy agent policy: {ex}"
        ) from ex
    if not isinstance(keys, list) or not keys:
        raise click.ClickException(
            f"{policy} has no integrityKeys, so no signature would count"
        )
    return frozenset(str(key).partition(":")[0] for key in keys)


def _unsigned_paths(
    *, receiver: str, toplevel: str, key_names: frozenset[str]
) -> list[str]:
    """Return the input-addressed paths that have no signature by a key of
    `key_names` on the receiver.

    A content-addressed path needs no signature. nix runs on the receiver:
    through a store or a cache across zones, it asks for each path in
    turn, and a closure takes minutes.

    Raises:
        click.ClickException: ssh or nix could not read the closure.
    """
    proc = subprocess.run(
        [
            "ssh",
            f"root@{receiver}",
            "nix",
            "path-info",
            "--json-format",
            "1",
            "--json",
            "--recursive",
            toplevel,
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise click.ClickException(
            f"could not read the closure of {toplevel} on {receiver}: "
            f"{proc.stderr.strip()}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise click.ClickException(
            f"nix path-info did not return JSON for {toplevel}: {ex}"
        ) from ex
    return sorted(
        path
        for path, info in payload.items()
        if isinstance(info, dict)
        and info.get("ca") is None
        and not any(
            str(sig).partition(":")[0] in key_names
            for sig in info.get("signatures") or ()
        )
    )


def _replace_instructions(receiver: str, paths: list[str]) -> str:
    """Return the commands that replace the copies of the receiver.

    `nix store repair` builds the path again when the substitution fails
    and the deriver of the path is valid. `max-jobs 0` without a builder
    makes that build fail.
    """
    local_cache = Path.home() / REPAIR_CACHE_NAME
    remote_cache = f"/root/{REPAIR_CACHE_NAME}"
    joined = " ".join(paths)
    return (
        f"{len(paths)} paths still have no integrity signature. The copy on "
        f"{receiver} differs from the copy of this host, or the copy of "
        "this host has no such signature either. To replace the copies of "
        "the receiver with the copies of this host, run:\n\n"
        f"  nix copy --to 'file://{local_cache}?compression=zstd' {joined}\n"
        f"  scp -r {local_cache} root@{receiver}:\n"
        f'  ssh root@{receiver} "nix store repair '
        f"--option substituters file://{remote_cache} "
        f"--option max-jobs 0 --option builders '' {joined}\"\n\n"
        "Then run this command again. If `nix store repair` cannot "
        "substitute a path, the copy of this host has no integrity "
        "signature either: the signer did not sign this closure"
    )
