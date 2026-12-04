# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `ai-agents ssh-ca`, against a development OpenBao: what `init`
makes and what it checks first, when `approve-cert` authorizes, and what
`request-cert` leaves behind."""

import dataclasses
import importlib.resources
import json
import os
import pty
import re
import secrets
import signal
import subprocess
import termios
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import IO, Any, NamedTuple, override

import hvac  # type: ignore[import-untyped]
import pytest
import requests
import requests.adapters
from click.testing import CliRunner, Result
from dobles import (  # type: ignore[import-untyped]
    allow,
    expect,
    no_builtin_verification,
)

import clan_destiny.openbao
import toolbelt
from clan_destiny.openbao import testing
from toolbelt.commands import utils
from toolbelt.commands.ai_agents import ssh_ca, ssh_cert_request

CLI = ("ai-agents", "ssh-ca")
PASS_DIR = "io/lightsd/pki/vault"
ROOT_TOKEN_PASS_NAME = f"{PASS_DIR}/root_token"
PASS_SUBDIR = f"{PASS_DIR}/ssh-ai-agents-ca"
MACHINES = ("host-a", "host-b", "host-c")
WORKSTATION = "wks-aaa"
APPROLE = "ai-agents-wks-aaa"
#: The approver that `init` makes.
OPERATOR = "operator"
#: An approver with the policy, outside the group.
OUTSIDER = "outsider"
#: An approver whose token has two uses: its authorize call is denied, as
#: the one of a token that expired.
HURRIED = "hurried"
ACCESSOR_OF_NO_REQUEST = "ZSyNhsflKMkNkkdbQyaK5XGU"
CODE = "4821"
PUBLIC_KEY = (
    "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIL/dYBk240FezC0AzU8rPwkLuvaZowdF7s/gjJUV2/lH "
    "clan-destiny-ai-agent-session"
)
FINGERPRINT = "SHA256:mfCObB5e0gjuVuPP3BHQiBw4/bZqnDDbLwZy4BG6hZA"
LOGIN = "POST auth/approle/login"
READ_ROLE = "GET ssh-ai-agents-ca/roles/root"
SIGN = "POST ssh-ai-agents-ca/sign/root"
UNWRAP = "POST sys/wrapping/unwrap"
REVIEW = "POST sys/control-group/request"
AUTHORIZE = "POST sys/control-group/authorize"
REVOKE_SELF = "POST auth/token/revoke-self"
HOLD = "hold SIGTERM"
RELEASE = "release SIGTERM"

type Body = dict[str, object]

GOOD_REQUEST: Body = {
    "public_key": PUBLIC_KEY,
    "valid_principals": "root@host-a,root@host-b",
    "ttl": "15m",
    "key_id": "ai-agents@wks-aaa: check disk usage",
}
#: The same request with a principal that is valid on every machine.
ROOT_EVERYWHERE: Body = GOOD_REQUEST | {"valid_principals": "root"}
#: What the operator must see before the question.
DISPLAY = (
    "  from:        the workstation wks-aaa (AppRole ai-agents-wks-aaa)",
    '  reason:      "check disk usage"',
    "  root on:     host-a\n               host-b",
    "  valid for:   15 minutes, from the time the session collects it",
    f"  session key: {FINGERPRINT}",
    "The session key shows which sandbox holds the certificate.",
)
#: The last start line, with the name of the time zone.
LAST_START_RE = re.compile(
    pattern=(
        r"^  last start:  \d{4}-\d{2}-\d{2} \d{2}:\d{2} \S+, "
        r"no new connection after this time$"
    ),
    flags=re.MULTILINE,
)


@dataclasses.dataclass
class Exchange:
    """What the commands exchanged with OpenBao."""

    #: Each call, as `<method> <path>`, and each change of the signal mask.
    calls: list[str]
    #: The tokens that OpenBao gave at a login.
    tokens: list[str]
    #: The accessor of the last request that OpenBao stored.
    accessor: str | None
    #: What the first unwraps raise, in place of the answer of OpenBao.
    unwrap_failures: Iterator[Exception]


class Recorder(requests.adapters.HTTPAdapter):
    """Send the requests of a client to OpenBao, and record them."""

    def __init__(self, exchange: Exchange) -> None:
        self.exchange = exchange
        requests.adapters.HTTPAdapter.__init__(self)

    @override
    def send(
        self,
        request: requests.PreparedRequest,
        *args: Any,
        **kwargs: Any,
    ) -> requests.Response:
        path = urllib.parse.urlsplit(str(request.url)).path
        call = f"{request.method} {path.removeprefix('/v1/')}"
        self.exchange.calls.append(call)
        if call == UNWRAP:
            failure = next(self.exchange.unwrap_failures, None)
            if failure is not None:
                raise failure
        response = requests.adapters.HTTPAdapter.send(
            self, request, *args, **kwargs
        )
        answer = response.json() if response.content else {}
        if answer.get("auth"):
            self.exchange.tokens.append(answer["auth"]["client_token"])
        if answer.get("wrap_info"):
            self.exchange.accessor = answer["wrap_info"]["accessor"]
        return response


@pytest.fixture
def exchange(bao_dev: testing.BaoDev) -> Exchange:
    """Point the commands at the development OpenBao, and record what
    they send to it."""
    exchange = Exchange(
        calls=[], tokens=[], accessor=None, unwrap_failures=iter(())
    )

    def client(token: str | None) -> clan_destiny.openbao.Client:
        made = bao_dev.client(token)
        made.session.mount(
            prefix="http://", adapter=Recorder(exchange=exchange)
        )
        return made

    allow(utils.openbao).client.and_return_result_of(client)
    return exchange


@pytest.fixture
def clan_machines() -> list[str]:
    """What `nix eval` gives for the machines of the clan that accept."""
    return []


@pytest.fixture
def clan_routers() -> list[str]:
    """What `nix eval` gives for the routers that the machines enrol."""
    return []


@pytest.fixture
def pass_store(
    bao_dev: testing.BaoDev, clan_machines: list[str], clan_routers: list[str]
) -> dict[str, str]:
    """Stand in for `pass`, with the root token in it, and for `nix eval`.
    Every other command runs."""
    entries = {ROOT_TOKEN_PASS_NAME: bao_dev.root_token}
    run_for_real = subprocess.run

    def show(path: str) -> str:
        if path not in entries:
            raise subprocess.CalledProcessError(
                returncode=1,
                cmd=["pass", "show", path],
                stderr=f"Error: {path} is not in the password store.",
            )
        return entries[path]

    def insert(path: str, value: str) -> None:
        entries[path] = value

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if args[:2] == ["pass", "ls"]:
            listed = any(name.startswith(f"{args[2]}/") for name in entries)
            return subprocess.CompletedProcess(
                args=args, returncode=0 if listed else 1, stdout=b"", stderr=b""
            )
        if args[:2] == ["nix", "eval"]:
            return subprocess.CompletedProcess(
                args=args,
                returncode=0,
                stdout=json.dumps(
                    {"machines": clan_machines, "routers": clan_routers}
                ),
                stderr="",
            )
        return run_for_real(args=args, **kwargs)

    allow(utils.pass_store).show.and_return_result_of(show)
    allow(utils.pass_store).set.and_return_result_of(insert)
    allow(subprocess).run.and_return_result_of(run)
    return entries


@pytest.fixture
def clan_vars() -> dict[str, dict[str, str]]:
    """Stand in for `clan vars set`: the vars that were set, by machine."""
    vars_by_machine: dict[str, dict[str, str]] = {}

    def vars_set(machine: str, items: dict[str, str]) -> None:
        vars_by_machine.setdefault(machine, {}).update(items)

    allow(utils.clan).vars_set.and_return_result_of(vars_set)
    return vars_by_machine


@pytest.fixture
def clan_root(tmp_path: Path) -> Iterator[Path]:
    """Run the test from the root of a clan repository."""
    with CliRunner().isolated_filesystem(temp_dir=tmp_path) as root:
        Path("inventory.json").write_text(data="{}")
        yield Path(root)


@pytest.fixture
def runtime_dir(tmp_path: Path) -> Path:
    """Stand in for the user runtime tmpfs."""
    path = tmp_path / "runtime"
    path.mkdir()
    allow(utils.runtime).user_dir.and_return(str(path))
    return path


def _invoke(*args: str, input: IO[bytes] | None = None) -> Result:
    # `time.sleep`, `signal.pthread_sigmask` and `termios.tcflush` are
    # builtins, and dobles cannot check their arguments.
    with no_builtin_verification():
        return CliRunner().invoke(toolbelt.main, [*CLI, *args], input=input)


def _init(*options: str) -> Result:
    machines = (option for name in MACHINES for option in ("--machine", name))
    return _invoke("init", "--approver-name", OPERATOR, *machines, *options)


class Provisioned(NamedTuple):
    root: clan_destiny.openbao.Client
    #: The credential of the workstation, for `request-cert`.
    role_id_path: Path
    secret_id_path: Path


@pytest.fixture
def provisioned(
    bao_dev: testing.BaoDev,
    exchange: Exchange,
    pass_store: dict[str, str],
    clan_vars: dict[str, dict[str, str]],
    clan_root: Path,
    runtime_dir: Path,
    tmp_path: Path,
) -> Provisioned:
    """Run `init`, then make what it leaves to the operator: the AppRole of
    a workstation. Add two approvers that cannot approve. The machine of
    the test becomes that workstation."""
    result = _init()
    assert result.exit_code == 0, result.output
    exchange.calls.clear()

    root = bao_dev.client(token=bao_dev.root_token)
    root.sys.enable_auth_method(method_type="approle")
    root.write_data(
        path=f"auth/approle/role/{APPROLE}",
        data={"token_policies": ssh_ca.REQUESTER_POLICY, "token_ttl": "1h"},
    )
    role_id = root.read(path=f"auth/approle/role/{APPROLE}/role-id")
    secret_id = root.write_data(path=f"auth/approle/role/{APPROLE}/secret-id")
    role_id_path = tmp_path / "role-id"
    secret_id_path = tmp_path / "secret-id"
    role_id_path.write_text(data=f"{role_id['data']['role_id']}\n")
    secret_id_path.write_text(data=f"{secret_id['data']['secret_id']}\n")
    allow(ssh_ca)._workstation.and_return(WORKSTATION)

    user = root.read(path=f"auth/userpass/users/{OPERATOR}")["data"]
    for name, num_uses in ((OUTSIDER, 3), (HURRIED, 2)):
        password = f"the-password-of-{name}"
        root.write_data(
            path=f"auth/userpass/users/{name}",
            data=user | {"password": password, "token_num_uses": num_uses},
        )
        pass_store[f"{name}/ssh-ai-agents-ca/approver-password"] = password
    return Provisioned(
        root=root, role_id_path=role_id_path, secret_id_path=secret_id_path
    )


def test_init_provisions(
    provisioned: Provisioned,
    bao_dev: testing.BaoDev,
    pass_store: dict[str, str],
    clan_vars: dict[str, dict[str, str]],
    runtime_dir: Path,
) -> None:
    root = provisioned.root

    role = root.read(path=ssh_cert_request.SignerRole.ROLE_PATH)["data"]
    assert role["allowed_users"] == "root@host-a,root@host-b,root@host-c"
    assert role["allowed_extensions"] == ""
    ca = root.read(path="ssh-ai-agents-ca/config/ca")["data"]
    # The var goes to the first machine of the role.
    (public_key,) = clan_vars["host-a"].values()
    assert public_key.split()[:2] == ca["public_key"].split()[:2]
    assert "PRIVATE KEY" in pass_store[f"{PASS_SUBDIR}/private-key"]
    # The private key does not stay on the tmpfs.
    assert list(runtime_dir.iterdir()) == []

    policies = root.sys.list_policies()["data"]["policies"]
    assert {ssh_ca.REQUESTER_POLICY, ssh_ca.APPROVER_POLICY} <= set(policies)
    user = root.read(path=f"auth/userpass/users/{OPERATOR}")["data"]
    assert user["token_num_uses"] == 3
    assert user["token_ttl"] == user["token_max_ttl"] == 120
    assert user["token_no_default_policy"] is True
    assert user["token_policies"] == [ssh_ca.APPROVER_POLICY]
    entity = root.read(
        path=f"identity/entity/name/ssh-ai-agents-approvers-{OPERATOR}"
    )["data"]
    assert [alias["name"] for alias in entity["aliases"]] == [OPERATOR]
    group = root.read(path="identity/group/name/ssh-ai-agents-approvers")
    assert group["data"]["member_entity_ids"] == [entity["id"]]
    # The password in pass is the one of the user.
    approver = bao_dev.client(token=None)
    password = pass_store[f"{PASS_SUBDIR}/approver-password"]
    approver.auth.userpass.login(username=OPERATOR, password=password)


class BadOptionCase(NamedTuple):
    command: str
    options: tuple[str, ...]
    output: str


_BAD_OPTIONS: dict[str, BadOptionCase] = {
    "init-machine-in-upper-case": BadOptionCase(
        command="init",
        options=("--machine", "host-a", "--machine", "Host-A"),
        output="not usable in a principal: Host-A",
    ),
    "init-machine-with-a-domain": BadOptionCase(
        command="init",
        options=("--machine", "host-a.example"),
        output="not usable in a principal: host-a.example",
    ),
    "init-machine-empty": BadOptionCase(
        command="init",
        options=("--machine", ""),
        output="not usable in a principal",
    ),
    "sync-role-machine-with-a-user": BadOptionCase(
        command="sync-role",
        options=("--machine", "root@host-a"),
        output="not usable in a principal: root@host-a",
    ),
    "init-approver-with-a-path": BadOptionCase(
        command="init",
        options=("--machine", "host-a", "--approver-name", "x/../../leak"),
        output="is not usable as a userpass user name",
    ),
    "approve-cert-approver-with-a-path": BadOptionCase(
        command="approve-cert",
        options=("--approver-name", "x/../../../../secret/leak"),
        output="is not usable as a userpass user name",
    ),
    "approve-cert-approver-in-upper-case": BadOptionCase(
        command="approve-cert",
        options=("--approver-name", "Operator"),
        output="is not usable as a userpass user name",
    ),
}


@pytest.mark.parametrize(
    argnames="command, options, output",
    argvalues=tuple(_BAD_OPTIONS.values()),
    ids=tuple(_BAD_OPTIONS),
)
def test_an_option_is_checked_before_anything_is_read(
    clan_root: Path,
    command: str,
    options: tuple[str, ...],
    output: str,
) -> None:
    expect(utils.pass_store).show.never()
    expect(utils.openbao).client.never()
    expect(subprocess).run.never()

    result = _invoke(command, *options)

    assert result.exit_code == 2, result.output
    assert output in result.output


class Leftover(NamedTuple):
    #: Make what an earlier run, or another use of OpenBao, can have left.
    leave: Callable[[clan_destiny.openbao.Client, dict[str, str]], object]
    named: str


def _leave_the_clan_var(
    root: clan_destiny.openbao.Client, pass_store: dict[str, str]
) -> None:
    ssh_ca.CA_VAR_PATH.parent.mkdir(parents=True)
    ssh_ca.CA_VAR_PATH.write_text(data="ssh-ed25519 AAAA\n")


_LEFTOVERS: dict[str, Leftover] = {
    "mount": Leftover(
        leave=lambda root, pass_store: root.sys.enable_secrets_engine(
            backend_type="kv", path="ssh-ai-agents-ca"
        ),
        named="the mount ssh-ai-agents-ca/",
    ),
    "userpass-user": Leftover(
        leave=lambda root, pass_store: (
            root.sys.enable_auth_method(method_type="userpass"),
            root.write_data(
                path=f"auth/userpass/users/{OPERATOR}",
                data={"password": "another-password"},
            ),
        ),
        named=f"the userpass user {OPERATOR}",
    ),
    "entity": Leftover(
        leave=lambda root, pass_store: root.write_data(
            path="identity/entity",
            data={"name": f"ssh-ai-agents-approvers-{OPERATOR}"},
        ),
        named=f"the identity entity ssh-ai-agents-approvers-{OPERATOR}",
    ),
    "group": Leftover(
        leave=lambda root, pass_store: root.write_data(
            path="identity/group", data={"name": "ssh-ai-agents-approvers"}
        ),
        named="the identity group ssh-ai-agents-approvers",
    ),
    "pass-directory": Leftover(
        leave=lambda root, pass_store: pass_store.update(
            {f"{PASS_SUBDIR}/private-key": "the key of a live CA"}
        ),
        named=f"the pass directory {PASS_SUBDIR}",
    ),
    "clan-var": Leftover(
        leave=_leave_the_clan_var,
        named="the clan var clan-destiny-ai-agents-ssh-ca/ssh-public-key",
    ),
}


@pytest.mark.parametrize(
    argnames="leave, named",
    argvalues=tuple(_LEFTOVERS.values()),
    ids=tuple(_LEFTOVERS),
)
def test_init_replaces_nothing(
    bao_dev: testing.BaoDev,
    exchange: Exchange,
    pass_store: dict[str, str],
    clan_vars: dict[str, dict[str, str]],
    clan_root: Path,
    runtime_dir: Path,
    leave: Callable[[clan_destiny.openbao.Client, dict[str, str]], object],
    named: str,
) -> None:
    leave(bao_dev.client(token=bao_dev.root_token), pass_store)
    entries_before = dict(pass_store)

    result = _init()

    assert result.exit_code == 1, result.output
    assert "Refusing to run" in result.output
    assert named in result.output
    # Reads only: nothing is written to OpenBao, to pass or to the vars.
    assert exchange.calls != []
    assert [
        call for call in exchange.calls if not call.startswith("GET ")
    ] == []
    assert pass_store == entries_before
    assert clan_vars == {}
    assert list(runtime_dir.iterdir()) == []


class SyncRoleCase(NamedTuple):
    options: tuple[str, ...]
    #: What `nix eval` gives.
    clan_machines: tuple[str, ...]
    exit_code: int
    output: str
    allowed_users: str
    clan_routers: tuple[str, ...] = ()


_INITIAL_ALLOWED_USERS = "root@host-a,root@host-b,root@host-c"
_SYNC_ROLE_CASES: dict[str, SyncRoleCase] = {
    "the-machines-of-the-options": SyncRoleCase(
        options=("--machine", "host-d", "--machine", "host-a"),
        clan_machines=("host-z",),
        exit_code=0,
        output="",
        allowed_users="root@host-a,root@host-d",
    ),
    "the-machines-of-the-clan": SyncRoleCase(
        options=(),
        clan_machines=("host-e", "host-b"),
        exit_code=0,
        output="",
        allowed_users="root@host-b,root@host-e",
    ),
    "no-machine-of-the-clan-accepts": SyncRoleCase(
        options=(),
        clan_machines=(),
        exit_code=1,
        output="no machine accepts the certificates",
        allowed_users=_INITIAL_ALLOWED_USERS,
    ),
    "a-machine-of-the-clan-with-a-bad-name": SyncRoleCase(
        options=(),
        clan_machines=("host-a", "Host_B"),
        exit_code=1,
        output="not usable in a principal: Host_B",
        allowed_users=_INITIAL_ALLOWED_USERS,
    ),
    "the-machines-and-the-routers-of-the-clan": SyncRoleCase(
        options=(),
        clan_machines=("host-e", "host-b"),
        clan_routers=("router-c", "router-c", "router-a"),
        exit_code=0,
        output="",
        allowed_users="root@host-b,root@host-e,root@router-a,root@router-c",
    ),
    "only-routers": SyncRoleCase(
        options=(),
        clan_machines=(),
        clan_routers=("router-a",),
        exit_code=0,
        output="",
        allowed_users="root@router-a",
    ),
    "a-router-with-the-name-of-a-machine": SyncRoleCase(
        options=(),
        clan_machines=("host-a", "host-b"),
        clan_routers=("host-b",),
        exit_code=1,
        output="host-b is the name of a machine that accepts and of a router",
        allowed_users=_INITIAL_ALLOWED_USERS,
    ),
    "a-router-with-a-bad-name": SyncRoleCase(
        options=(),
        clan_machines=("host-a",),
        clan_routers=("Router_B",),
        exit_code=1,
        output="not usable in a principal: Router_B",
        allowed_users=_INITIAL_ALLOWED_USERS,
    ),
}


@pytest.mark.parametrize(
    argnames="case",
    argvalues=tuple(_SYNC_ROLE_CASES.values()),
    ids=tuple(_SYNC_ROLE_CASES),
)
def test_sync_role(
    provisioned: Provisioned,
    clan_machines: list[str],
    clan_routers: list[str],
    case: SyncRoleCase,
) -> None:
    clan_machines.extend(case.clan_machines)
    clan_routers.extend(case.clan_routers)

    result = _invoke("sync-role", *case.options)

    assert result.exit_code == case.exit_code, result.output
    # click wraps the message of an error.
    assert case.output in " ".join(result.output.split())
    role = provisioned.root.read(path=ssh_cert_request.SignerRole.ROLE_PATH)[
        "data"
    ]
    assert role["allowed_users"] == case.allowed_users


@pytest.fixture
def requester(
    provisioned: Provisioned,
    bao_dev: testing.BaoDev,
) -> clan_destiny.openbao.Client:
    """A client with the token of the AppRole of the workstation."""
    client = bao_dev.client(token=None)
    client.approle_login(
        role_id_path=provisioned.role_id_path,
        secret_id_path=provisioned.secret_id_path,
        mount_point="approle",
    )
    return client


class Terminal(NamedTuple):
    #: What the operator types goes here.
    keyboard: IO[bytes]
    #: The standard input of the command: a terminal.
    stdin: IO[bytes]


@pytest.fixture
def terminal() -> Iterator[Terminal]:
    """A terminal for the standard input of `approve-cert`, with a code
    that the test knows, and no discard of what the test typed early."""
    allow(secrets).choice.and_return(*CODE)
    allow(termios).tcflush.and_return(None)
    keyboard_fd, stdin_fd = pty.openpty()
    with (
        os.fdopen(keyboard_fd, mode="wb", buffering=0) as keyboard,
        os.fdopen(stdin_fd, mode="rb") as stdin,
    ):
        yield Terminal(keyboard=keyboard, stdin=stdin)


class ApproveCase(NamedTuple):
    #: The request that waits in OpenBao, or None for an accessor that
    #: OpenBao does not know.
    request: Body | None
    approver: str
    answer: str
    shows: bool
    #: The calls after the login and before the revocation.
    calls: tuple[str, ...]
    approved: bool
    exit_code: int
    output: str


_APPROVE_CASES: dict[str, ApproveCase] = {
    "approved": ApproveCase(
        request=GOOD_REQUEST,
        approver=OPERATOR,
        answer=CODE,
        shows=True,
        calls=(REVIEW, AUTHORIZE),
        approved=True,
        exit_code=0,
        output="Approved.",
    ),
    "another-code": ApproveCase(
        request=GOOD_REQUEST,
        approver=OPERATOR,
        answer="1234",
        shows=True,
        calls=(REVIEW,),
        approved=False,
        exit_code=1,
        output="Declined.",
    ),
    "a-yes": ApproveCase(
        request=GOOD_REQUEST,
        approver=OPERATOR,
        answer="y",
        shows=True,
        calls=(REVIEW,),
        approved=False,
        exit_code=1,
        output="Declined.",
    ),
    "no-answer": ApproveCase(
        request=GOOD_REQUEST,
        approver=OPERATOR,
        answer="",
        shows=True,
        calls=(REVIEW,),
        approved=False,
        exit_code=1,
        output="Declined.",
    ),
    "request-refused": ApproveCase(
        request=ROOT_EVERYWHERE,
        approver=OPERATOR,
        answer=CODE,
        shows=False,
        calls=(REVIEW,),
        approved=False,
        exit_code=1,
        output="Request refused: the principal 'root'",
    ),
    "unknown-accessor": ApproveCase(
        request=None,
        approver=OPERATOR,
        answer=CODE,
        shows=False,
        calls=(REVIEW,),
        approved=False,
        exit_code=1,
        output="No request has this accessor",
    ),
    "approver-outside-the-group": ApproveCase(
        request=GOOD_REQUEST,
        approver=OUTSIDER,
        answer=CODE,
        shows=True,
        calls=(REVIEW, AUTHORIZE),
        approved=False,
        exit_code=1,
        output="OpenBao did not count the approval",
    ),
    "authorize-call-denied": ApproveCase(
        request=GOOD_REQUEST,
        approver=HURRIED,
        answer=CODE,
        shows=True,
        calls=(REVIEW, AUTHORIZE),
        approved=False,
        exit_code=1,
        output="The token of the approver lasts 2m",
    ),
}


def _is_valid(root: clan_destiny.openbao.Client, token: str) -> bool:
    try:
        root.auth.token.lookup(token=token)
    except hvac.exceptions.VaultError:
        return False
    return True


@pytest.mark.parametrize(
    argnames=(
        "request_body, approver, answer, shows, calls, approved, exit_code, "
        "output"
    ),
    argvalues=tuple(_APPROVE_CASES.values()),
    ids=tuple(_APPROVE_CASES),
)
def test_approve_cert(
    provisioned: Provisioned,
    requester: clan_destiny.openbao.Client,
    exchange: Exchange,
    terminal: Terminal,
    request_body: Body | None,
    approver: str,
    answer: str,
    shows: bool,
    calls: tuple[str, ...],
    approved: bool,
    exit_code: int,
    output: str,
) -> None:
    accessor = ACCESSOR_OF_NO_REQUEST
    if request_body is not None:
        response = requester.write_data(
            path=ssh_cert_request.SignRequest.SIGN_PATH, data=request_body
        )
        accessor = response["wrap_info"]["accessor"]
    options = ["--approver-name", approver]
    if approver != OPERATOR:
        options += ["--pass-dir", approver]
    # The accessor comes first, at its own prompt.
    terminal.keyboard.write(f"{accessor}\n{answer}\n".encode())
    # What was typed before the question is dropped, and only then.
    discard = expect(termios).tcflush
    if shows:
        discard.once()
    else:
        discard.never()

    result = _invoke("approve-cert", *options, input=terminal.stdin)

    assert result.exit_code == exit_code, result.output
    assert output in result.output
    for line in DISPLAY:
        assert (line in result.output) is shows, line
    assert (LAST_START_RE.search(string=result.output) is not None) is shows
    # The token is revoked on every path, and it is the last call.
    login = f"POST auth/userpass/login/{approver}"
    assert exchange.calls == [login, *calls, REVOKE_SELF]
    (token,) = exchange.tokens
    assert not _is_valid(root=provisioned.root, token=token)
    if request_body is not None:
        review = provisioned.root.write_data(
            path="sys/control-group/request", data={"accessor": accessor}
        )
        assert review["data"]["approved"] is approved


def test_approve_cert_needs_a_terminal() -> None:
    # `CliRunner` gives a standard input that is not a terminal.
    expect(utils.pass_store).show.never()
    expect(utils.openbao).client.never()

    result = CliRunner().invoke(
        toolbelt.main,
        [*CLI, "approve-cert", "--approver-name", OPERATOR],
        input=f"{ACCESSOR_OF_NO_REQUEST}\ny\n",
    )

    assert result.exit_code == 1, result.output
    assert "needs a terminal" in result.output


_NOT_ACCESSORS: dict[str, str] = {
    "a-file-name": "@/etc/passwd",
    "a-hyphen": "-",
    # The prompt asks again for an empty line, not for spaces.
    "blank": "   ",
    "with-a-space": "ZSyNhsflKMkN kdbQyaK5XGU",
    "too-short": "ZSyNhsf",
}


@pytest.mark.parametrize(
    argnames="accessor",
    argvalues=tuple(_NOT_ACCESSORS.values()),
    ids=tuple(_NOT_ACCESSORS),
)
def test_approve_cert_reads_no_password_for_a_value_that_is_no_accessor(
    terminal: Terminal,
    accessor: str,
) -> None:
    # Not even `pass show`, which costs a touch.
    expect(utils.pass_store).show.never()
    expect(utils.openbao).client.never()
    terminal.keyboard.write(f"{accessor}\n".encode())

    result = _invoke(
        "approve-cert", "--approver-name", OPERATOR, input=terminal.stdin
    )

    assert result.exit_code == 1, result.output
    assert "is not an accessor" in result.output


@pytest.fixture
def sigterm_mask(exchange: Exchange) -> None:
    """Record where SIGTERM is held, instead of holding it."""

    # The mask before the hold, which the release must restore.
    previous: set[int] = {signal.SIGUSR1}

    def pthread_sigmask(how: int, mask: Iterable[int]) -> set[int]:
        if how == signal.SIG_BLOCK:
            assert set(mask) == {signal.SIGTERM}
            exchange.calls.append(HOLD)
        else:
            assert how == signal.SIG_SETMASK and set(mask) == previous
            exchange.calls.append(RELEASE)
        return previous

    allow(signal).pthread_sigmask.and_return_result_of(pthread_sigmask)
    allow(signal).signal.and_return(None)


@pytest.fixture
def operator(
    provisioned: Provisioned,
    bao_dev: testing.BaoDev,
    pass_store: dict[str, str],
    exchange: Exchange,
) -> dict[str, Callable[[], None]]:
    """What the operator can do while `request-cert` waits."""

    def approve() -> None:
        approver = bao_dev.client(token=None)
        password = pass_store[f"{PASS_SUBDIR}/approver-password"]
        approver.auth.userpass.login(username=OPERATOR, password=password)
        authorization = approver.write_data(
            path="sys/control-group/authorize",
            data={"accessor": exchange.accessor},
        )
        assert authorization["data"]["approved"] is True

    def narrow_the_role_then_approve() -> None:
        role = ssh_cert_request.SignerRole.from_machines(machines=["host-a"])
        provisioned.root.write_data(
            path=ssh_cert_request.SignerRole.ROLE_PATH, data=role.to_role_data()
        )
        approve()

    def revoke_the_requester() -> None:
        (token,) = exchange.tokens
        provisioned.root.auth.token.revoke(token=token)
        approve()

    return {
        "approves": approve,
        "narrows-the-role-then-approves": narrow_the_role_then_approve,
        "revokes-the-requester-then-approves": revoke_the_requester,
        "does-nothing": lambda: None,
    }


def _request_cert(
    provisioned: Provisioned, hosts: Iterable[str], reason: str
) -> Result:
    host_options = (option for host in hosts for option in ("--host", host))
    return _invoke(
        "request-cert",
        "--vault-role-id-path",
        str(provisioned.role_id_path),
        "--vault-secret-id-path",
        str(provisioned.secret_id_path),
        *host_options,
        "--reason",
        reason,
    )


class RequestCase(NamedTuple):
    #: What the operator does, and after which unwrap.
    operator: str
    after_unwrap: int
    #: What the first unwraps raise, in place of the answer of OpenBao.
    unwrap_failures: tuple[Exception, ...]
    #: How long the control group lets a request wait.
    wait: str
    #: The number of unwraps, or None when it depends on the clock.
    unwraps: int | None
    exit_code: int
    output: str


_REQUEST_CASES: dict[str, RequestCase] = {
    "approved-after-one-unwrap": RequestCase(
        operator="approves",
        after_unwrap=1,
        unwrap_failures=(),
        wait="5m",
        unwraps=2,
        exit_code=0,
        output="issued",
    ),
    "approved-after-three-unwraps": RequestCase(
        operator="approves",
        after_unwrap=3,
        unwrap_failures=(),
        wait="5m",
        unwraps=4,
        exit_code=0,
        output="issued",
    ),
    "openbao-not-reached-once": RequestCase(
        operator="approves",
        after_unwrap=1,
        unwrap_failures=(requests.ConnectionError("connection refused"),),
        wait="5m",
        unwraps=2,
        exit_code=0,
        output="issued",
    ),
    "openbao-failed-by-itself-after-the-approval": RequestCase(
        operator="approves",
        after_unwrap=1,
        unwrap_failures=(
            requests.ConnectionError("connection refused"),
            hvac.exceptions.VaultDown("Vault is sealed"),
        ),
        wait="5m",
        unwraps=3,
        exit_code=0,
        output="issued",
    ),
    "refused-by-the-role-after-the-approval": RequestCase(
        operator="narrows-the-role-then-approves",
        after_unwrap=1,
        unwrap_failures=(),
        wait="5m",
        unwraps=2,
        exit_code=1,
        output="root@host-b is not a valid value",
    ),
    # The unwrap runs the stored request as the requester.
    "requester-token-revoked-before-the-unwrap": RequestCase(
        operator="revokes-the-requester-then-approves",
        after_unwrap=1,
        unwrap_failures=(),
        wait="5m",
        unwraps=2,
        exit_code=1,
        output="(Forbidden): permission denied",
    ),
    "expired": RequestCase(
        operator="does-nothing",
        after_unwrap=1,
        unwrap_failures=(),
        wait="2s",
        unwraps=None,
        exit_code=1,
        output="it expired",
    ),
}


@pytest.mark.usefixtures("sigterm_mask")
@pytest.mark.parametrize(
    argnames=(
        "operator_action, after_unwrap, unwrap_failures, wait, unwraps, "
        "exit_code, output"
    ),
    argvalues=tuple(_REQUEST_CASES.values()),
    ids=tuple(_REQUEST_CASES),
)
def test_request_cert(
    provisioned: Provisioned,
    exchange: Exchange,
    runtime_dir: Path,
    operator: dict[str, Callable[[], None]],
    operator_action: str,
    after_unwrap: int,
    unwrap_failures: tuple[Exception, ...],
    wait: str,
    unwraps: int | None,
    exit_code: int,
    output: str,
) -> None:
    policies = importlib.resources.files(anchor="toolbelt.vault_policies")
    policy = (policies / f"{ssh_ca.REQUESTER_POLICY}.hcl").read_text()
    assert 'ttl = "5m"' in policy
    provisioned.root.sys.create_or_update_policy(
        name=ssh_ca.REQUESTER_POLICY,
        policy=policy.replace('ttl = "5m"', f'ttl = "{wait}"'),
    )
    exchange.unwrap_failures = iter(unwrap_failures)
    sleep_for_real = time.sleep

    def sleep(seconds: float) -> None:
        assert seconds == ssh_ca.UNWRAP_POLL_INTERVAL_S
        if exchange.calls.count(UNWRAP) == after_unwrap:
            operator[operator_action]()
        sleep_for_real(0.1)

    allow(time).sleep.and_return_result_of(sleep)

    result = _request_cert(
        provisioned=provisioned,
        hosts=("host-a", "host-b"),
        reason="check disk usage",
    )

    assert result.exit_code == exit_code, result.output
    assert output in result.output
    assert next(exchange.unwrap_failures, None) is None
    # SIGTERM waits for the end of the login and of the revocation. The
    # token of the requester is revoked on every path, as the last call.
    before = [HOLD, LOGIN, RELEASE, READ_ROLE, SIGN]
    after = [HOLD, REVOKE_SELF, RELEASE]
    if unwraps is None:
        unwraps = exchange.calls.count(UNWRAP)
        assert unwraps > 1
    assert exchange.calls == [*before, *([UNWRAP] * unwraps), *after]
    (token,) = exchange.tokens
    assert not _is_valid(root=provisioned.root, token=token)
    session_dirs = list(runtime_dir.iterdir())
    if exit_code != 0:
        assert session_dirs == []
        return
    (session_dir,) = session_dirs
    key = session_dir / "id_ed25519"
    cert = session_dir / "id_ed25519-cert.pub"
    listing = subprocess.run(
        args=["ssh-keygen", "-L", "-f", str(cert)],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert "ai-agents@wks-aaa: check disk usage" in listing
    assert re.search(
        pattern=r"Principals:\s+root@host-a\s+root@host-b", string=listing
    )
    ssh_config = session_dir / "ssh_config"
    assert ssh_config.read_text().splitlines() == [
        f"IdentityFile {key}",
        f"CertificateFile {cert}",
        "IdentitiesOnly yes",
        "User root",
    ]
    assert f"ssh -F {ssh_config} <host>" in result.output
    assert f"accessor:    {exchange.accessor}" in result.output
    assert result.output.endswith(f"{key}\n")


class NotSentCase(NamedTuple):
    hosts: tuple[str, ...]
    reason: str
    #: The calls to OpenBao, and the changes of the signal mask.
    calls: tuple[str, ...]
    outputs: tuple[str, ...]


_NOT_SENT_CASES: dict[str, NotSentCase] = {
    "machine-that-does-not-accept": NotSentCase(
        hosts=("host-a", "host-z"),
        reason="check disk usage",
        calls=(HOLD, LOGIN, RELEASE, READ_ROLE, HOLD, REVOKE_SELF, RELEASE),
        outputs=(
            "Not machines that accept these certificates: host-z.",
            "The ones that do are: host-a, host-b, host-c.",
            "`clan-destiny ai-agents ssh-ca sync-role` adds it",
        ),
    ),
    "reason-that-the-approver-refuses": NotSentCase(
        hosts=("host-a",),
        reason="fine  valid for: 5 minutes",
        calls=(),
        outputs=("Cannot send this request",),
    ),
}


@pytest.mark.usefixtures("sigterm_mask")
@pytest.mark.parametrize(
    argnames="hosts, reason, calls, outputs",
    argvalues=tuple(_NOT_SENT_CASES.values()),
    ids=tuple(_NOT_SENT_CASES),
)
def test_request_cert_sends_nothing(
    provisioned: Provisioned,
    exchange: Exchange,
    runtime_dir: Path,
    hosts: tuple[str, ...],
    reason: str,
    calls: tuple[str, ...],
    outputs: tuple[str, ...],
) -> None:
    result = _request_cert(provisioned=provisioned, hosts=hosts, reason=reason)

    assert result.exit_code == 1, result.output
    for output in outputs:
        assert output in result.output
    assert tuple(exchange.calls) == calls
    for token in exchange.tokens:
        assert not _is_valid(root=provisioned.root, token=token)
    assert list(runtime_dir.iterdir()) == []


def test_request_cert_names_the_credential_it_cannot_read(
    provisioned: Provisioned,
    exchange: Exchange,
    runtime_dir: Path,
    sigterm_mask: None,
) -> None:
    provisioned.secret_id_path.unlink()

    result = _request_cert(
        provisioned=provisioned,
        hosts=("host-a",),
        reason="check disk usage",
    )

    assert result.exit_code == 1, result.output
    assert (
        f"Cannot read the AppRole credentials of the workstation {WORKSTATION}"
        in result.output
    )
    assert "requester.enable" in result.output
    assert f"rotate-approle --role {APPROLE}" in result.output
    assert "CLAUDE_SANDBOX_RUN_PATHS" in result.output
    # No login was made, so there is no token to revoke.
    assert exchange.calls == [HOLD, RELEASE]
    assert list(runtime_dir.iterdir()) == []
