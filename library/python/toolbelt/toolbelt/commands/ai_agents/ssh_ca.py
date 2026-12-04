# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import contextlib
import datetime
import functools
import getpass
import hvac  # type: ignore[import-untyped]
import importlib.resources
import json
import logging
import os
import re
import requests
import secrets
import shutil
import signal
import socket
import string
import subprocess
import sys
import tempfile
import termios
import time
import types

from collections.abc import Generator
from pathlib import Path
from typing import NamedTuple, NoReturn, Self

import clan_destiny.openbao

from .. import utils
from . import ssh_cert_request
from .ssh_cert_request import ENGINE_PATH, MAX_TTL_MINUTES, SIGNER_ROLE

REQUESTER_POLICY = "ssh-ai-agents-requester"
APPROVER_POLICY = "ssh-ai-agents-approver"
APPROVERS_GROUP = "ssh-ai-agents-approvers"
CA_GENERATOR = "clan-destiny-ai-agents-ssh-ca"
CA_VAR = f"{CA_GENERATOR}/ssh-public-key"
CA_VAR_PATH = Path("vars", "shared", CA_VAR, "value")
REQUESTER_GENERATOR = "clan-destiny-ai-agents-ssh-ca-requester"
REQUESTER_ROLE_ID_VAR = "vaultRoleId"
REQUESTER_SECRET_ID_VAR = "vaultSecretId"
#: Where a deployment puts the secret vars of a machine, in a directory with
#: the name of the machine.
MACHINE_SECRETS_DIR = Path("/run/secrets/vars/per-machine")
#: pasta puts this before the host name of the sandbox that it makes.
PASTA_HOSTNAME_PREFIX = "pasta-"
PASS_SUBDIR = "ssh-ai-agents-ca"
PASS_ESCROW_ENTRY = "private-key"
PASS_APPROVER_ENTRY = "approver-password"
APPROLE_MOUNT = "approle"

APPROVER_TOKEN_TTL = "2m"
# One review, one authorize, one revoke-self. An authorize call fails when it
# is the last use of its token, so the count cannot be 2.
APPROVER_TOKEN_NUM_USES = 3
UNWRAP_POLL_INTERVAL_S = 2.0
CONFIRMATION_CODE_DIGITS = 4
# OpenBao gives this one error, with the status 400, for a request that waits
# for its approval and for a wrapping token that expired. A request that the
# role refuses after the approval has the same status.
NOT_APPROVED_ERROR = "wrapping token is not valid or does not exist"

_ACCESSOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}")
_APPROVER_NAME_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")


def _validate_approver_name(
    ctx: click.Context,
    param: click.Parameter,
    value: str,
) -> str:
    # The name is a part of the login path.
    if _APPROVER_NAME_RE.fullmatch(value) is None:
        raise click.BadParameter(
            f"{value!r} is not usable as a userpass user name; it must "
            f"match {_APPROVER_NAME_RE.pattern}."
        )
    return value


def _validate_machines(
    ctx: click.Context,
    param: click.Parameter,
    value: tuple[str, ...],
) -> ssh_cert_request.SignerRole | None:
    if not value:
        return None
    try:
        return ssh_cert_request.SignerRole.from_machines(machines=value)
    except ssh_cert_request.Refused as ex:
        raise click.BadParameter(f"{ex}.")


@functools.cache
def _workstation() -> str:
    """The clan machine name of this workstation, which is its host name."""
    return socket.gethostname().removeprefix(PASTA_HOSTNAME_PREFIX)


pass_dir_option = click.option(
    "--pass-dir",
    default="io/lightsd/pki/vault",
    show_default=True,
    help=(
        "The `pass` directory of the OpenBao secrets. The secrets of this CA "
        f"are under {PASS_SUBDIR}/ in it."
    ),
)
vault_root_token_option = click.option(
    "--vault-root-token-pass-name",
    default="io/lightsd/pki/vault/root_token",
    show_default=True,
    help="The name of the `pass` secret where the Vault root token lives.",
)
approver_name_option = click.option(
    "--approver-name",
    default=getpass.getuser,
    show_default="the current login name",
    callback=_validate_approver_name,
    help="The name of the OpenBao userpass user that approves requests.",
)
machines_option = click.option(
    "--machine",
    "role",
    multiple=True,
    callback=_validate_machines,
    help=(
        "A machine that a certificate can name. Give it once for each "
        "machine. Default: every NixOS machine of the clan flake in the "
        "current directory that sets "
        "clan-destiny.ai-agents.ssh-ca.host.enable."
    ),
)


@click.group(
    name="ssh-ca",
    help="""The SSH CA that lets an AI agent session log in as root.

Each certificate needs the approval of the operator, names the machines
it is valid on, and is valid for a short time.
""",
)
def ssh_ca() -> None:
    pass


@ssh_ca.command(
    name="init",
    help=f"""Provision the OpenBao SSH CA for AI agent sessions.

A one-off, operator-run command. It:

\b
1. generates an ed25519 CA keypair on a user runtime tmpfs,
2. escrows the private key in pass beside the Vault root token,
3. mounts the SSH secrets engine at {ENGINE_PATH},
4. imports the CA keypair as the default issuer,
5. publishes the CA public key to the {CA_VAR} clan var,
6. creates the `{SIGNER_ROLE}` signer role,
7. writes the {REQUESTER_POLICY} and {APPROVER_POLICY} policies,
8. creates the userpass user that approves requests, with a new password
   stored in pass, and makes it a member of {APPROVERS_GROUP}.

It stops before step 1 if any of these exists already. It does NOT create
an AppRole; that is `vault rotate-approle`, once for each workstation. On
a partial failure it does NOT roll back: clean up what it made by hand
and re-run.
""",
)
@click.option(
    "--clan-vars-machine",
    help=(
        "Machine argument passed to `clan vars set` for the shared "
        "generator (a shared var still requires a machine on the CLI). It "
        "must be a machine that accepts the certificates. Default: the "
        "first of them."
    ),
)
@pass_dir_option
@vault_root_token_option
@approver_name_option
@machines_option
@utils.clan.ensure_root_directory
@utils.openbao.report_errors
def init(
    clan_vars_machine: str | None,
    pass_dir: str,
    vault_root_token_pass_name: str,
    approver_name: str,
    role: ssh_cert_request.SignerRole | None,
) -> None:
    role = role or _clan_signer_role()
    root_token = _pass_show(name=vault_root_token_pass_name)
    root = utils.openbao.client(token=root_token)
    entity_name = f"{APPROVERS_GROUP}-{approver_name}"
    pass_subdir = os.path.join(pass_dir, PASS_SUBDIR)

    # Stop when something that the steps below make is there already. They
    # would replace a live CA, an escrowed key, the password and the
    # policies of a user, or the members of a group, with no way back.
    present: list[str] = []
    if f"{ENGINE_PATH}/" in root.sys.list_mounted_secrets_engines()["data"]:
        present.append(f"the mount {ENGINE_PATH}/")
    in_openbao = {
        f"the userpass user {approver_name}": (
            f"auth/userpass/users/{approver_name}"
        ),
        f"the identity entity {entity_name}": (
            f"identity/entity/name/{entity_name}"
        ),
        f"the identity group {APPROVERS_GROUP}": (
            f"identity/group/name/{APPROVERS_GROUP}"
        ),
    }
    # A read of a path with no value gives None.
    present.extend(
        what
        for what, path in in_openbao.items()
        if root.read(path=path) is not None
    )
    listing = subprocess.run(
        args=["pass", "ls", pass_subdir], capture_output=True
    )
    if listing.returncode == 0:
        present.append(f"the pass directory {pass_subdir}")
    if CA_VAR_PATH.exists():
        present.append(f"the clan var {CA_VAR}")
    if present:
        raise click.ClickException(
            f"Refusing to run: {'; '.join(present)} exist already, and init "
            f"would replace them. Remove what an earlier run left, by hand, "
            f"before you run init again."
        )

    # Make the CA key pair. The private key is on a tmpfs for this block
    # only, then in pass and in OpenBao.
    tmp_dir = tempfile.mkdtemp(dir=utils.runtime.user_dir())
    try:
        key_path = Path(tmp_dir, ENGINE_PATH)
        _ssh_keygen(key_path=key_path, comment="clan-destiny AI agents CA")
        private_key = key_path.read_text()
        public_key = key_path.with_suffix(suffix=".pub").read_text()
    finally:
        shutil.rmtree(path=tmp_dir, ignore_errors=True)

    escrow = os.path.join(pass_subdir, PASS_ESCROW_ENTRY)
    logging.info(f"Escrowing the CA private key in pass at {escrow}")
    utils.pass_store.set(path=escrow, value=private_key)

    logging.info(f"Mounting the SSH secrets engine at {ENGINE_PATH}")
    root.sys.enable_secrets_engine(backend_type="ssh", path=ENGINE_PATH)

    logging.info("Importing the CA keypair as the default issuer")
    root.write_data(
        path=f"{ENGINE_PATH}/config/ca",
        data={"private_key": private_key, "public_key": public_key},
    )

    logging.info("Publishing the CA public key to clan vars")
    utils.clan.vars_set(
        machine=clan_vars_machine or role.machines[0],
        items={CA_VAR: public_key},
    )

    _write_role(root=root, role=role)

    policies = importlib.resources.files(anchor="toolbelt.vault_policies")
    for name in (REQUESTER_POLICY, APPROVER_POLICY):
        logging.info(f"Writing the {name} policy")
        policy = (policies / f"{name}.hcl").read_text()
        root.sys.create_or_update_policy(name=name, policy=policy)

    # Create the userpass user of the approver, with a new password.
    auth_methods = root.sys.list_auth_methods()["data"]
    if "userpass/" not in auth_methods:
        logging.info("Enabling the userpass auth method at userpass/")
        root.sys.enable_auth_method(method_type="userpass")
        auth_methods = root.sys.list_auth_methods()["data"]
    password = secrets.token_urlsafe(nbytes=32)
    pass_name = _approver_pass_name(pass_dir=pass_dir)
    logging.info(f"Storing the approver password in pass at {pass_name}")
    utils.pass_store.set(path=pass_name, value=password)
    logging.info(f"Creating the userpass user {approver_name}")
    user = {
        "password": password,
        "token_policies": [APPROVER_POLICY],
        "token_no_default_policy": True,
        "token_ttl": APPROVER_TOKEN_TTL,
        "token_max_ttl": APPROVER_TOKEN_TTL,
        "token_num_uses": APPROVER_TOKEN_NUM_USES,
    }
    root.write_data(path=f"auth/userpass/users/{approver_name}", data=user)

    # A control group counts approvals by identity group, so the user needs
    # an entity, and the entity must be in the group, before its first login.
    logging.info(f"Creating the identity entity {entity_name}")
    entity = root.write_data(path="identity/entity", data={"name": entity_name})
    entity_id = entity["data"]["id"]
    alias = {
        "name": approver_name,
        "canonical_id": entity_id,
        "mount_accessor": auth_methods["userpass/"]["accessor"],
    }
    root.write_data(path="identity/entity-alias", data=alias)
    logging.info(f"Creating the identity group {APPROVERS_GROUP}")
    group = {"name": APPROVERS_GROUP, "member_entity_ids": [entity_id]}
    root.write_data(path="identity/group", data=group)

    approle = ssh_cert_request.approle_of(workstation="<workstation>")
    logging.info(
        f"Done. Create an AppRole next, once for each workstation:\n"
        f"  clan-destiny vault rotate-approle --role {approle} "
        f"--vault-policy {REQUESTER_POLICY} "
        f"--vars-generator {REQUESTER_GENERATOR} "
        f"--machine <workstation>"
    )


@ssh_ca.command(
    name="sync-role",
    help=f"""Write the `{SIGNER_ROLE}` signer role again.

The role lists the principal of each machine that a certificate can
name. Run this command after a machine starts or stops accepting the
certificates of this CA.
""",
)
@vault_root_token_option
@machines_option
@utils.clan.ensure_root_directory
@utils.openbao.report_errors
def sync_role(
    vault_root_token_pass_name: str,
    role: ssh_cert_request.SignerRole | None,
) -> None:
    role = role or _clan_signer_role()
    root_token = _pass_show(name=vault_root_token_pass_name)
    _write_role(root=utils.openbao.client(token=root_token), role=role)


@ssh_ca.command(
    name="request-cert",
    help="""Request a root certificate for some machines, and wait for it.

Run by the AI agent session. It makes a new key pair on a user runtime
tmpfs, sends the sign request, prints the accessor that the operator
gives to `approve-cert`, and waits. When the operator approves, it writes
the certificate beside the key and prints the path of the private key on
stdout. All other output goes to stderr.

The request expires if the operator does not approve it in time.
""",
)
@click.option(
    "--host",
    "hosts",
    multiple=True,
    required=True,
    help=(
        "A machine to log in to. Give it once for each machine, "
        f"{ssh_cert_request.SignRequest.MAX_MACHINES} at most."
    ),
)
@click.option(
    "--reason",
    required=True,
    help=(
        "Why the session needs root on these machines: a few words, "
        f"{ssh_cert_request.SignRequest.MAX_REASON_LENGTH} characters at "
        "most."
    ),
)
@click.option(
    "--ttl-minutes",
    type=click.IntRange(min=1, max=MAX_TTL_MINUTES),
    default=ssh_cert_request.SignerRole.CERT_TTL_MINUTES,
    show_default=True,
    help="How long the certificate can start a new connection.",
)
@click.option(
    "--vault-role-id-path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=MACHINE_SECRETS_DIR / _workstation() / REQUESTER_GENERATOR / REQUESTER_ROLE_ID_VAR,
    show_default=True,
    help="The file with the role id of the AppRole of this workstation.",
)  # fmt: skip
@click.option(
    "--vault-secret-id-path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=MACHINE_SECRETS_DIR / _workstation() / REQUESTER_GENERATOR / REQUESTER_SECRET_ID_VAR,
    show_default=True,
    help="The file with the secret id of the AppRole of this workstation.",
)  # fmt: skip
@utils.openbao.report_errors
def request_cert(
    hosts: tuple[str, ...],
    reason: str,
    ttl_minutes: int,
    vault_role_id_path: Path,
    vault_secret_id_path: Path,
) -> None:
    # A time limit of the caller ends this command with SIGTERM; the token
    # and the session directory must not stay behind.
    signal.signal(signal.SIGTERM, _exit_on_signal)

    workstation = _workstation()
    approle = ssh_cert_request.approle_of(workstation=workstation)
    session_dir = Path(
        tempfile.mkdtemp(
            prefix="ai-agents-ssh-ca-", dir=utils.runtime.user_dir()
        )
    )
    try:
        key_path = session_dir / "id_ed25519"
        _ssh_keygen(key_path=key_path, comment="clan-destiny-ai-agent-session")
        public_key_path = key_path.with_suffix(suffix=".pub")
        try:
            request = ssh_cert_request.SignRequest.from_options(
                public_key=public_key_path.read_text(),
                machines=hosts,
                ttl_minutes=ttl_minutes,
                workstation=workstation,
                reason=reason,
            )
        except ssh_cert_request.Refused as ex:
            raise click.ClickException(f"Cannot send this request: {ex}.")

        requester = utils.openbao.client(token=None)
        try:
            # SIGTERM waits until the client holds the token, so that the
            # `finally` below can revoke it.
            with _sigterm_deferred():
                try:
                    requester.approle_login(
                        role_id_path=vault_role_id_path,
                        secret_id_path=vault_secret_id_path,
                        mount_point=APPROLE_MOUNT,
                    )
                except OSError as ex:
                    raise click.ClickException(
                        f"Cannot read the AppRole credentials of the "
                        f"workstation {workstation}: {ex}. There are three "
                        f"possible causes. This machine does not set "
                        f"clan-destiny.ai-agents.ssh-ca.requester.enable. "
                        f"`clan-destiny vault rotate-approle --role "
                        f"{approle}` has not set the credentials yet. The "
                        f"sandbox does not bind them: "
                        f"CLAUDE_SANDBOX_RUN_PATHS must name "
                        f"{vault_role_id_path} and {vault_secret_id_path}, "
                        f"and a sandbox started before a new secret id was "
                        f"deployed must start again."
                    )

            # Refuse a machine that the signer role does not list: OpenBao
            # would refuse it only after the approval.
            role_data = requester.read(
                path=ssh_cert_request.SignerRole.ROLE_PATH
            )
            try:
                role = ssh_cert_request.SignerRole.from_role_data(
                    data=(role_data or {}).get("data") or {}
                )
            except ssh_cert_request.Refused as ex:
                raise click.ClickException(f"Cannot check the machines: {ex}.")
            outside = [m for m in request.machines if m not in role.machines]
            if outside:
                raise click.ClickException(
                    f"Not machines that accept these certificates: "
                    f"{', '.join(outside)}. The ones that do are: "
                    f"{', '.join(role.machines)}. If the operator has just "
                    f"enabled a machine, `clan-destiny ai-agents ssh-ca "
                    f"sync-role` adds it."
                )

            # Send the request. OpenBao stores it, and answers with a
            # wrapping token in place of the certificate.
            pending = PendingRequest.from_sign_response(
                response=requester.write_data(
                    path=ssh_cert_request.SignRequest.SIGN_PATH,
                    data=request.to_request_data(),
                )
            )
            announcement = (
                "Certificate request sent. It needs the approval of the "
                "operator.",
                f"  root on:     {', '.join(request.machines)}",
                f"  valid for:   {request.ttl_minutes} minutes",
                f'  reason:      "{request.reason}"',
                f"  session key: {request.fingerprint}",
                f"  expires in:  {pending.ttl_s} seconds",
                f"  accessor:    {pending.accessor}",
                "The operator runs `clan-destiny ai-agents ssh-ca "
                "approve-cert`",
                "outside this sandbox, and gives it the accessor.",
            )
            click.echo("\n".join(announcement), err=True)

            # Wait for the approval: try to exchange the wrapping token
            # until OpenBao signs, or until the request expires.
            wrapped = utils.openbao.client(token=pending.wrap_token)
            deadline = time.monotonic() + pending.ttl_s
            signed_key = None
            while signed_key is None and time.monotonic() < deadline:
                try:
                    signed_key = wrapped.sys.unwrap()["data"]["signed_key"]
                except (
                    hvac.exceptions.VaultError,
                    requests.RequestException,
                ) as ex:
                    transient = clan_destiny.openbao.is_transient(error=ex)
                    not_approved = isinstance(
                        ex, hvac.exceptions.InvalidRequest
                    ) and any(
                        NOT_APPROVED_ERROR in error for error in ex.errors or ()
                    )
                    if not (transient or not_approved):
                        raise
                    if transient:
                        logging.warning(
                            f"OpenBao did not answer, trying again: {ex}"
                        )
                    time.sleep(UNWRAP_POLL_INTERVAL_S)
            if signed_key is None:
                raise click.ClickException(
                    f"The operator did not approve the request in "
                    f"{pending.ttl_s} seconds, and it expired. Send a new "
                    f"request."
                )
        finally:
            # The unwrap runs the sign request with this token, so the token
            # must stay valid until here. Its end also ends the exchange.
            if requester.token:
                with _sigterm_deferred():
                    _revoke_self(client=requester)

        cert_path = key_path.with_name(name=f"{key_path.name}-cert.pub")
        cert_path.write_text(signed_key)
        # In the sandbox, a file that root owns outside shows as owned by
        # nobody, and ssh refuses such a configuration file: `~/.ssh/config`
        # and the files that `/etc/ssh/ssh_config` includes. `ssh -F` with
        # this file reads neither.
        ssh_config_path = key_path.with_name(name="ssh_config")
        ssh_config = (
            f"IdentityFile {key_path}",
            f"CertificateFile {cert_path}",
            "IdentitiesOnly yes",
            "User root",
        )
        ssh_config_path.write_text("".join(f"{line}\n" for line in ssh_config))
    except BaseException:
        shutil.rmtree(path=session_dir, ignore_errors=True)
        raise

    click.echo(
        f"Certificate issued. Connect with: ssh -F {ssh_config_path} <host>",
        err=True,
    )
    click.echo(str(key_path))


@ssh_ca.command(
    name="approve-cert",
    help="""Review one certificate request, and approve it.

Run by the operator, in a terminal outside the sandbox of the AI agent
session. It asks for the accessor of the request, reads the approver
password from pass, shows the request as OpenBao stored it, and asks for
a code that it prints with the request.

What the approval gives is on the `root on` and `last start` lines. Read
them before the code.
""",
)
@approver_name_option
@pass_dir_option
@utils.openbao.report_errors
def approve_cert(approver_name: str, pass_dir: str) -> None:
    if not sys.stdin.isatty():
        raise click.ClickException(
            "approve-cert needs a terminal on its standard input: the "
            "operator must type the confirmation after the request is "
            "shown. Run it in a terminal, with nothing piped into it."
        )
    # The form is checked before `pass show`, so that a value that is not
    # an accessor does not cost a touch.
    accessor = click.prompt(text="Accessor of the request").strip()
    if _ACCESSOR_RE.fullmatch(accessor) is None:
        raise click.ClickException(
            f"{accessor!r} is not an accessor; it must match "
            f"{_ACCESSOR_RE.pattern}."
        )

    password = _pass_show(name=_approver_pass_name(pass_dir=pass_dir))
    approver = utils.openbao.client(token=None)
    approver.auth.userpass.login(username=approver_name, password=password)
    try:
        # Review: read the request as OpenBao stored it, and check it.
        try:
            review = approver.write_data(
                path="sys/control-group/request", data={"accessor": accessor}
            )
        except hvac.exceptions.InvalidRequest as ex:
            raise click.ClickException(
                f"No request has this accessor. The accessor is wrong, or "
                f"the request expired. OpenBao answered: {ex}"
            )
        try:
            request = ssh_cert_request.SignRequest.from_review(
                review=review["data"]
            )
        except ssh_cert_request.Refused as ex:
            raise click.ClickException(f"Request refused: {ex}.")

        approle = ssh_cert_request.approle_of(workstation=request.workstation)
        now = datetime.datetime.now().astimezone()
        last_start = request.last_start(approved_at=now)
        first, *others = request.machines
        display = (
            f"Certificate request {accessor}",
            f"  from:        the workstation {request.workstation} "
            f"(AppRole {approle})",
            f'  reason:      "{request.reason}"',
            f"  root on:     {first}",
            *(f"               {machine}" for machine in others),
            f"  valid for:   {request.ttl_minutes} minutes, from the time "
            f"the session collects it",
            f"  last start:  {last_start:%Y-%m-%d %H:%M %Z}, no new "
            f"connection after this time",
            f"  session key: {request.fingerprint}",
            "The machines and the last start are what this approval gives.",
            "The session key shows which sandbox holds the certificate.",
        )
        click.echo("\n".join(display))

        # Ask for the consent. A `y` typed or pasted before the request was
        # on the screen is not an answer to it: drop what is pending, and
        # ask for a value that nobody could type before this line.
        code = "".join(
            secrets.choice(seq=string.digits)
            for _ in range(CONFIRMATION_CODE_DIGITS)
        )
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
        answer = click.prompt(
            text=f"Type {code} to approve, or anything else to decline",
            default="",
            show_default=False,
        )
        if answer.strip() != code:
            raise click.ClickException(
                "Declined. The request is not approved, and it expires by "
                "itself."
            )

        # Authorize. OpenBao answers without an error when the caller is
        # not in the group.
        try:
            authorization = approver.write_data(
                path="sys/control-group/authorize", data={"accessor": accessor}
            )
        except hvac.exceptions.Forbidden:
            raise click.ClickException(
                f"OpenBao denied the approval call. The token of the "
                f"approver lasts {APPROVER_TOKEN_TTL}: run the command "
                f"again, and answer within that time."
            )
        if authorization["data"]["approved"] is not True:
            raise click.ClickException(
                f"OpenBao did not count the approval. Check that the "
                f"identity entity of the userpass user {approver_name} is a "
                f"member of the group {APPROVERS_GROUP}."
            )
    finally:
        _revoke_self(client=approver)

    click.echo("Approved.", err=True)


class PendingRequest(NamedTuple):
    wrap_token: str
    accessor: str
    ttl_s: int

    @classmethod
    def from_sign_response(cls, response: object) -> Self:
        # An answer with no body is not a dict.
        wrap_info = (
            response.get("wrap_info") if isinstance(response, dict) else None
        )
        if not wrap_info:
            raise click.ClickException(
                "OpenBao did not wrap the sign request, so no control group "
                "applied to it. Check that the token of the request carries "
                f"the {REQUESTER_POLICY} policy, and that the control group "
                "of this policy sets a ttl."
            )
        return cls(
            wrap_token=wrap_info["token"],
            accessor=wrap_info["accessor"],
            ttl_s=wrap_info["ttl"],
        )


def _clan_signer_role() -> ssh_cert_request.SignerRole:
    """Build the role for the machines and the routers of the clan flake that
    accept."""
    attribute = ".#nixosConfigurations"
    # An installer image has no such options. A machine names the router that
    # it enrols; the router is not a configuration of the flake.
    accepting = """
        configs: let
          names = builtins.attrNames configs;
          cfg = name:
            configs.${name}.config.clan-destiny.ai-agents.ssh-ca or { };
        in {
          machines =
            builtins.filter (name: (cfg name).host.enable or false) names;
          routers = builtins.concatMap (name:
            if (cfg name).unifi-router.enable or false
            then [ (cfg name).unifi-router.name ] else [ ]) names;
        }
    """
    result = subprocess.run(
        args=["nix", "eval", "--json", attribute, "--apply", accepting],
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise click.ClickException(
            f"Cannot list the machines of the clan with `nix eval "
            f"{attribute}`; give them with --machine instead:\n"
            f"{result.stderr.strip()}"
        )
    names = json.loads(result.stdout)
    machines: list[str] = names["machines"]
    routers: list[str] = names["routers"]
    # One principal is one host: a certificate for the machine would also be
    # a certificate for the router.
    if both := sorted(set(machines) & set(routers)):
        raise click.ClickException(
            f"Cannot build the signer role: {', '.join(both)} is the name "
            f"of a machine that accepts and of a router. Give the router "
            f"another name in "
            f"clan-destiny.ai-agents.ssh-ca.unifi-router.name."
        )
    try:
        return ssh_cert_request.SignerRole.from_machines(
            machines=[*machines, *routers]
        )
    except ssh_cert_request.Refused as ex:
        raise click.ClickException(
            f"Cannot build the signer role from the machines of the clan: "
            f"{ex}. Set clan-destiny.ai-agents.ssh-ca.host.enable on a "
            f"machine first, or give the machines with --machine."
        )


def _pass_show(name: str) -> str:
    try:
        return utils.pass_store.show(path=name)
    except subprocess.CalledProcessError as ex:
        raise click.ClickException(
            f"`pass show {name}` failed with status {ex.returncode}: "
            f"{(ex.stderr or '').strip()}. Check that the entry exists and "
            f"that the hardware key is present."
        )


def _approver_pass_name(pass_dir: str) -> str:
    return os.path.join(pass_dir, PASS_SUBDIR, PASS_APPROVER_ENTRY)


def _write_role(
    root: clan_destiny.openbao.Client, role: ssh_cert_request.SignerRole
) -> None:
    logging.info(
        f"Writing the {SIGNER_ROLE} role for {len(role.machines)} machines: "
        f"{', '.join(role.machines)}"
    )
    root.write_data(
        path=ssh_cert_request.SignerRole.ROLE_PATH, data=role.to_role_data()
    )


def _ssh_keygen(key_path: Path, comment: str) -> None:
    argv = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment]
    result = subprocess.run(
        args=[*argv, "-f", str(key_path)],
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise click.ClickException(
            f"ssh-keygen could not make a key pair at {key_path}:\n"
            f"{result.stderr.strip()}"
        )


def _exit_on_signal(signum: int, frame: types.FrameType | None) -> NoReturn:
    raise SystemExit(128 + signum)


@contextlib.contextmanager
def _sigterm_deferred() -> Generator[None]:
    """Hold a SIGTERM until the block ends, then restore the signal mask."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _revoke_self(client: clan_destiny.openbao.Client) -> None:
    # The callers are in a `finally`: an error here must not replace theirs.
    try:
        client.logout(revoke_token=True)
    except (hvac.exceptions.VaultError, requests.RequestException) as ex:
        logging.warning(f"Could not revoke a token; it expires soon: {ex}")
