# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import subprocess

from pathlib import Path
from typing import NamedTuple

import pexpect  # type: ignore[import-untyped]
import pytest

from click.testing import CliRunner
from dobles import InstanceDouble, expect  # type: ignore[import-untyped]

import toolbelt

from toolbelt.commands.utils import udm

DATA = Path(__file__).parent / "data" / "routing-policy.json"


def test_load_routing_policy_reads_the_cfr_sample() -> None:
    assert udm.load_routing_policy(DATA) == [
        udm.PolicyRule(
            udm.Family.INET6, 32498, udm.Action.LOOKUP,
            iif="br6", table="201.eth8",
        ),
        udm.PolicyRule(
            udm.Family.INET6, 32499, udm.Action.UNREACHABLE, iif="br6",
        ),
    ]


def test_load_routing_policy_rejects_non_array(tmp_path: Path) -> None:
    bad = tmp_path / "object.json"
    bad.write_text('{"family": "inet6"}')
    with pytest.raises(ValueError, match="must hold a JSON array"):
        udm.load_routing_policy(bad)


class ArgvCase(NamedTuple):
    rule: udm.PolicyRule
    add: list[str]
    delete: list[str]
    # Must match `ip rule show` verbatim (after "PREF:") for the reconcile's
    # skip-if-present compare; confirmed on the UDM (iproute2, kernel 4.19).
    show: str


ARGV_CASES: list[ArgvCase] = [
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET6, 32498, udm.Action.LOOKUP,
            iif="br6", table="201.eth8",
        ),
        ["ip", "-6", "rule", "add", "iif", "br6",
         "lookup", "201.eth8", "pref", "32498"],
        ["ip", "-6", "rule", "del", "pref", "32498"],
        "from all iif br6 lookup 201.eth8",
    ),
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET6, 32499, udm.Action.UNREACHABLE, iif="br6",
        ),
        ["ip", "-6", "rule", "add", "iif", "br6",
         "unreachable", "pref", "32499"],
        ["ip", "-6", "rule", "del", "pref", "32499"],
        "from all iif br6 unreachable",
    ),
    ArgvCase(
        udm.PolicyRule(
            udm.Family.INET, 100, udm.Action.LOOKUP,
            from_prefix="203.0.113.0/24", table="42",
        ),
        ["ip", "-4", "rule", "add", "from", "203.0.113.0/24",
         "lookup", "42", "pref", "100"],
        ["ip", "-4", "rule", "del", "pref", "100"],
        "from 203.0.113.0/24 lookup 42",
    ),
]


@pytest.mark.parametrize("case", ARGV_CASES)
def test_add_argv(case: ArgvCase) -> None:
    assert case.rule.add_argv() == case.add


@pytest.mark.parametrize("case", ARGV_CASES)
def test_del_argv(case: ArgvCase) -> None:
    assert case.rule.del_argv() == case.delete


@pytest.mark.parametrize("case", ARGV_CASES)
def test_show_body(case: ArgvCase) -> None:
    assert case.rule.show_body() == case.show


class BadCase(NamedTuple):
    raw: object
    match: str


BAD_CASES: list[BadCase] = [
    BadCase(
        {"family": "inet6", "priority": 1, "action": "lookup",
         "iif": "br6"},
        "requires 'table'",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable",
         "iif": "br6", "table": "42"},
        "only valid with action 'lookup'",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable"},
        "needs at least one selector",
    ),
    BadCase(
        {"family": "v6", "priority": 1, "action": "unreachable",
         "iif": "br6"},
        "not a valid Family",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "drop",
         "iif": "br6"},
        "not a valid Action",
    ),
    BadCase(
        {"priority": 1, "action": "unreachable", "iif": "br6"},
        "must be an object",
    ),
    BadCase(
        ["not", "an", "object"],
        "must be an object",
    ),
    BadCase(
        {"family": "inet6", "priority": 1, "action": "unreachable",
         "iif": 6},
        "'iif' must be a string or null",
    ),
]


@pytest.mark.parametrize("case", BAD_CASES)
def test_parse_rejects(case: BadCase) -> None:
    with pytest.raises(ValueError, match=case.match):
        udm.PolicyRule.parse(case.raw)


HOST = "gateway.example.invalid"
DEST = f"root@{HOST}"
PASSWORD = "not-a-password"
AUTHORIZED_KEYS_PATH = ".ssh/authorized_keys"
CA_LINE = 'cert-authority,principals="root@gateway" ssh-ed25519 AAAA ca\n'


class AuthorizedKeysCase(NamedTuple):
    #: What `cat` prints on the UDM, and its status.
    installed: str
    cat_status: int
    #: The content of --authorized-keys-file; None when the option is absent.
    wanted: str | None
    #: How many times the command reads the file on the UDM, and writes it.
    reads: int
    writes: int


AUTHORIZED_KEYS_CASES: dict[str, AuthorizedKeysCase] = {
    "the-same-keys": AuthorizedKeysCase(
        installed=CA_LINE, cat_status=0, wanted=CA_LINE, reads=1, writes=0,
    ),
    "no-file-and-no-keys": AuthorizedKeysCase(
        installed="", cat_status=1, wanted="", reads=1, writes=0,
    ),
    "no-file": AuthorizedKeysCase(
        installed="", cat_status=1, wanted=CA_LINE, reads=1, writes=1,
    ),
    "another-key": AuthorizedKeysCase(
        installed=f"ssh-ed25519 BBBB other\n{CA_LINE}",
        cat_status=0,
        wanted=CA_LINE,
        reads=1,
        writes=1,
    ),
    "keys-to-remove": AuthorizedKeysCase(
        installed=CA_LINE, cat_status=0, wanted="", reads=1, writes=1,
    ),
    "the-option-is-absent": AuthorizedKeysCase(
        installed=CA_LINE, cat_status=0, wanted=None, reads=0, writes=0,
    ),
}


@pytest.mark.parametrize(
    argnames="case",
    argvalues=tuple(AUTHORIZED_KEYS_CASES.values()),
    ids=tuple(AUTHORIZED_KEYS_CASES),
)
def test_reconcile_authorized_keys(
    tmp_path: Path, case: AuthorizedKeysCase
) -> None:
    def is_read(argv: list[str], **kwargs: object) -> bool:
        return argv[0] == "ssh" and argv[-3:] == [
            DEST, "cat", AUTHORIZED_KEYS_PATH,
        ]

    def is_write(argv: list[str], **kwargs: object) -> bool:
        # One shell command, which ends with the rename onto the file.
        rename = f"&& mv {AUTHORIZED_KEYS_PATH}.new {AUTHORIZED_KEYS_PATH}"
        return (
            argv[0] == "ssh"
            and argv[-2] == DEST
            and argv[-1].endswith(rename)
            and kwargs["input"] == case.wanted
            and kwargs["check"] is True
        )

    def is_other(argv: list[str], **kwargs: object) -> bool:
        return argv[0] == "scp" or "sysctl" in argv or "-O" in argv

    # The ssh master asks for the password, and ends with the status 0.
    master = InstanceDouble("pexpect.spawn", exitstatus=0)
    expect(master).expect.and_return(0).twice()
    expect(master).sendline.with_args(PASSWORD).once()
    expect(master).close.once()
    expect(pexpect).spawn.and_return(master).once()
    done: subprocess.CompletedProcess[str]
    done = subprocess.CompletedProcess(args=[], returncode=0)
    read: subprocess.CompletedProcess[str]
    read = subprocess.CompletedProcess(
        args=[], returncode=case.cat_status, stdout=case.installed
    )
    # The sysctl drop-in, the sysctl settings, and the end of the ssh master.
    others = expect(subprocess).run.with_args_validator(is_other)
    others.and_return(done).exactly(3)
    reads = expect(subprocess).run.with_args_validator(is_read)
    reads.and_return(read).exactly(case.reads)
    writes = expect(subprocess).run.with_args_validator(is_write)
    writes.and_return(done).exactly(case.writes)
    password_file = tmp_path / "password"
    password_file.write_text(f"{PASSWORD}\n")
    options = ["--host", HOST, "--password-file", str(password_file)]
    if case.wanted is not None:
        keys_file = tmp_path / "authorized_keys"
        keys_file.write_text(case.wanted)
        options += ["--authorized-keys-file", str(keys_file)]

    result = CliRunner().invoke(toolbelt.main, ["udm", "reconcile", *options])

    assert result.exit_code == 0, result.output
