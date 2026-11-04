# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Issue the certificate authorities and the certificates of the CI fleet.

The buildbot authority (Ed25519) signs the certificate of the worker
listener of the master. The nix-grpc-store authority (ECDSA P-256) signs the
certificates of the store copy link. Do not use the nix-grpc-store authority
for a different purpose: `--client-ca` of nix-grpc-store-daemon accepts all the
certificates that it signs.
"""

import logging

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

_ALGO_ED25519 = "ed25519"
_ALGO_ECDSA = "ecdsa"
_ECDSA_SIZE = 256


@click.group(help="Certificates for the continuous integration fleet")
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
