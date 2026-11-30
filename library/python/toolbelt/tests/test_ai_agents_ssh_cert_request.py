# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the sign request of `ai-agents ssh-ca`: which requests the
approver accepts, which signer roles the requester accepts, and how it
names the session key."""

import base64
import contextlib
import datetime
import re
from importlib import resources
from typing import NamedTuple

import pytest

from toolbelt.commands.ai_agents import ssh_cert_request

PUBLIC_KEY = (
    "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIL/dYBk240FezC0AzU8rPwkLuvaZowdF7s/gjJUV2/lH "
    "clan-destiny-ai-agent-session"
)
#: What `ssh-keygen -l` prints for `PUBLIC_KEY`.
FINGERPRINT = "SHA256:mfCObB5e0gjuVuPP3BHQiBw4/bZqnDDbLwZy4BG6hZA"
#: Valid base64, but not the wire form of an ed25519 key.
NOT_A_KEY_BLOB = "bm90IGFuIGVkMjU1MTkga2V5"
KEY_BLOB = base64.b64decode(PUBLIC_KEY.split(sep=" ")[1])

type RequestData = dict[str, object]
type RoleData = dict[str, object]
type ExpectedOutcome = (
    pytest.RaisesExc[ssh_cert_request.Refused] | contextlib.nullcontext[None]
)

GOOD_DATA: RequestData = {
    "public_key": PUBLIC_KEY,
    "valid_principals": "root@host-a,root@host-b",
    "ttl": "15m",
    "key_id": "ai-agents@wks-aaa: check disk usage",
}


def _entity(role_name: str, mount_type: str = "approle") -> dict[str, object]:
    alias = {"metadata": {"role_name": role_name}, "mount_type": mount_type}
    return {"aliases": [alias]}


GOOD_REVIEW: dict[str, object] = {
    "approved": False,
    "authorizations": [],
    "request_data": GOOD_DATA,
    "request_entity": _entity(role_name="ai-agents-wks-aaa"),
    "request_operation": "update",
    "request_path": "ssh-ai-agents-ca/sign/root",
}


def _data(**changes: object) -> RequestData:
    return GOOD_DATA | changes


def _data_without(name: str) -> RequestData:
    return {key: value for key, value in GOOD_DATA.items() if key != name}


def _key_with_blob(blob: bytes) -> str:
    return f"ssh-ed25519 {base64.b64encode(blob).decode()}"


def _principals(count: int) -> str:
    return ",".join(f"root@host-{index}" for index in range(count))


def _reason(reason: str) -> RequestData:
    return _data(key_id=f"ai-agents@wks-aaa: {reason}")


def _review(**changes: object) -> dict[str, object]:
    return GOOD_REVIEW | changes


def _refused(match: str) -> pytest.RaisesExc[ssh_cert_request.Refused]:
    return pytest.raises(ssh_cert_request.Refused, match=match)


def _accepted() -> contextlib.nullcontext[None]:
    return contextlib.nullcontext()


class DataCase(NamedTuple):
    data: RequestData
    expected: ExpectedOutcome


_DATA_CASES: dict[str, DataCase] = {
    "accepted": DataCase(data=GOOD_DATA, expected=_accepted()),
    "one-machine": DataCase(
        data=_data(valid_principals="root@host-a"), expected=_accepted()
    ),
    "the-most-machines": DataCase(
        data=_data(valid_principals=_principals(count=16)),
        expected=_accepted(),
    ),
    "key-without-comment": DataCase(
        data=_data(public_key=PUBLIC_KEY.rsplit(sep=" ", maxsplit=1)[0]),
        expected=_accepted(),
    ),
    "longest-ttl": DataCase(data=_data(ttl="60m"), expected=_accepted()),
    "longest-reason": DataCase(
        data=_reason(reason="x" * 60), expected=_accepted()
    ),
    "extension-added": DataCase(
        data=_data(extensions={"permit-port-forwarding": ""}),
        expected=_refused(r"unexpected \['extensions'\]"),
    ),
    "critical-option-added": DataCase(
        data=_data(critical_options={"force-command": "/bin/true"}),
        expected=_refused(r"unexpected \['critical_options'\]"),
    ),
    "certificate-type-added": DataCase(
        data=_data(cert_type="host"),
        expected=_refused(r"unexpected \['cert_type'\]"),
    ),
    "ttl-missing": DataCase(
        data=_data_without(name="ttl"), expected=_refused(r"missing \['ttl'\]")
    ),
    "principals-missing": DataCase(
        data=_data_without(name="valid_principals"),
        expected=_refused(r"missing \['valid_principals'\]"),
    ),
    "ttl-in-hours": DataCase(
        data=_data(ttl="1h"), expected=_refused("number of minutes")
    ),
    "ttl-in-seconds": DataCase(
        data=_data(ttl="900"), expected=_refused("number of minutes")
    ),
    "ttl-with-seconds-after": DataCase(
        data=_data(ttl="15m30s"), expected=_refused("number of minutes")
    ),
    "ttl-zero": DataCase(
        data=_data(ttl="0m"), expected=_refused("number of minutes")
    ),
    "ttl-above-the-maximum": DataCase(
        data=_data(ttl="61m"), expected=_refused("above the maximum")
    ),
    "ttl-given-twice": DataCase(
        data=_data(ttl=["15m", "24h"]),
        expected=_refused("ttl is not a string"),
    ),
    "principal-root": DataCase(
        data=_data(valid_principals="root"),
        expected=_refused("principal 'root'"),
    ),
    "principal-of-another-user": DataCase(
        data=_data(valid_principals="kal@host-a"),
        expected=_refused("principal 'kal@host-a'"),
    ),
    "principal-empty": DataCase(
        data=_data(valid_principals=""), expected=_refused("principal ''")
    ),
    "principal-wildcard": DataCase(
        data=_data(valid_principals="root@*"),
        expected=_refused(r"principal 'root@\*'"),
    ),
    "principal-upper-case": DataCase(
        data=_data(valid_principals="root@Host-A"),
        expected=_refused("principal 'root@Host-A'"),
    ),
    "principal-with-a-domain": DataCase(
        data=_data(valid_principals="root@host-a.example"),
        expected=_refused("principal 'root@host-a.example'"),
    ),
    "principal-with-a-space": DataCase(
        data=_data(valid_principals="root@host-a, root@host-b"),
        expected=_refused("principal ' root@host-b'"),
    ),
    "principal-twice": DataCase(
        data=_data(valid_principals="root@host-a,root@host-a"),
        expected=_refused("listed twice"),
    ),
    "one-machine-too-many": DataCase(
        data=_data(valid_principals=_principals(count=17)),
        expected=_refused("names 17 machines"),
    ),
    "reason-with-an-escape-sequence": DataCase(
        data=_reason(reason="fine\x1b[2Jnot fine"), expected=_refused("key id")
    ),
    "reason-with-a-second-line": DataCase(
        data=_reason(reason="fine\n  root on: nobody"),
        expected=_refused("key id"),
    ),
    "reason-with-two-spaces": DataCase(
        data=_reason(reason="fine  valid for: 5 minutes"),
        expected=_refused("key id"),
    ),
    "reason-with-a-space-at-the-end": DataCase(
        data=_reason(reason="fine "), expected=_refused("key id")
    ),
    "reason-with-a-quote": DataCase(
        data=_reason(reason='fine" root on: "nobody'),
        expected=_refused("key id"),
    ),
    "reason-with-a-letter-outside-ascii": DataCase(
        data=_reason(reason="vérifier"), expected=_refused("key id")
    ),
    "reason-too-long": DataCase(
        data=_reason(reason="x" * 61), expected=_refused("61 characters")
    ),
    "reason-empty": DataCase(
        data=_reason(reason=""), expected=_refused("key id")
    ),
    "key-id-without-a-workstation": DataCase(
        data=_data(key_id="check disk usage"), expected=_refused("key id")
    ),
    "key-id-with-an-upper-case-workstation": DataCase(
        data=_data(key_id="ai-agents@WKS-aaa: check disk usage"),
        expected=_refused("key id"),
    ),
    "key-of-another-type": DataCase(
        data=_data(public_key=PUBLIC_KEY.replace("ssh-ed25519", "ssh-rsa")),
        expected=_refused("not one line of the form"),
    ),
    "key-on-two-lines": DataCase(
        data=_data(public_key=f"{PUBLIC_KEY}\n{PUBLIC_KEY}"),
        expected=_refused("not one line of the form"),
    ),
    "key-with-a-line-end": DataCase(
        data=_data(public_key=f"{PUBLIC_KEY}\n"),
        expected=_refused("not one line of the form"),
    ),
    "key-not-base64": DataCase(
        data=_data(public_key="ssh-ed25519 AAAA="),
        expected=_refused("not valid base64"),
    ),
    "key-not-a-key": DataCase(
        data=_data(public_key=f"ssh-ed25519 {NOT_A_KEY_BLOB}"),
        expected=_refused("not an ssh-ed25519 key"),
    ),
    "key-one-byte-too-long": DataCase(
        data=_data(public_key=_key_with_blob(blob=KEY_BLOB + b"\x00")),
        expected=_refused("not an ssh-ed25519 key"),
    ),
    "key-one-byte-too-short": DataCase(
        data=_data(public_key=_key_with_blob(blob=KEY_BLOB[:-1])),
        expected=_refused("not an ssh-ed25519 key"),
    ),
}


@pytest.mark.parametrize(
    argnames="data, expected",
    argvalues=tuple(_DATA_CASES.values()),
    ids=tuple(_DATA_CASES),
)
def test_request_data(data: RequestData, expected: ExpectedOutcome) -> None:
    with expected:
        ssh_cert_request.SignRequest.from_request_data(data=data)


class ReviewCase(NamedTuple):
    review: dict[str, object]
    expected: ExpectedOutcome


_REVIEW_CASES: dict[str, ReviewCase] = {
    "accepted": ReviewCase(review=GOOD_REVIEW, expected=_accepted()),
    "another-path": ReviewCase(
        review=_review(request_path="ssh-backups-ca/sign/sshd-agent"),
        expected=_refused("not for ssh-ai-agents-ca/sign/root"),
    ),
    "another-role-of-the-mount": ReviewCase(
        review=_review(request_path="ssh-ai-agents-ca/sign/other"),
        expected=_refused("not for ssh-ai-agents-ca/sign/root"),
    ),
    "read-operation": ReviewCase(
        review=_review(request_operation="read"),
        expected=_refused("operation is 'read'"),
    ),
    "operation-that-is-a-list": ReviewCase(
        review=_review(request_operation=["update"]),
        expected=_refused("operation is"),
    ),
    "already-approved": ReviewCase(
        review=_review(approved=True), expected=_refused("already approved")
    ),
    "requester-without-an-entity": ReviewCase(
        review=_review(request_entity=None),
        expected=_refused("exactly one identity alias"),
    ),
    "requester-with-two-aliases": ReviewCase(
        review=_review(
            request_entity={
                "aliases": [
                    {
                        "metadata": {"role_name": "ai-agents-wks-aaa"},
                        "mount_type": "approle",
                    },
                    {"metadata": {}, "mount_type": "userpass"},
                ]
            }
        ),
        expected=_refused("exactly one identity alias"),
    ),
    "requester-is-another-approle": ReviewCase(
        review=_review(request_entity=_entity(role_name="backups")),
        expected=_refused("not an AppRole named ai-agents-<workstation>"),
    ),
    "requester-is-an-approle-with-the-prefix-only": ReviewCase(
        review=_review(request_entity=_entity(role_name="ai-agents-")),
        expected=_refused("not an AppRole named ai-agents-<workstation>"),
    ),
    "requester-is-a-userpass-user": ReviewCase(
        review=_review(
            request_entity=_entity(
                role_name="ai-agents-wks-aaa", mount_type="userpass"
            )
        ),
        expected=_refused("not an AppRole named ai-agents-<workstation>"),
    ),
    "key-id-names-another-workstation": ReviewCase(
        review=_review(request_entity=_entity(role_name="ai-agents-wks-bbb")),
        expected=_refused(
            "names the workstation wks-aaa.* the AppRole of wks-bbb"
        ),
    ),
    "data-refused": ReviewCase(
        review=_review(request_data=_data(valid_principals="root")),
        expected=_refused("principal 'root'"),
    ),
    "no-data": ReviewCase(
        review=_review(request_data=None), expected=_refused("no data")
    ),
}


@pytest.mark.parametrize(
    argnames="review, expected",
    argvalues=tuple(_REVIEW_CASES.values()),
    ids=tuple(_REVIEW_CASES),
)
def test_review(review: dict[str, object], expected: ExpectedOutcome) -> None:
    with expected:
        ssh_cert_request.SignRequest.from_review(review=review)


def test_the_fingerprint_is_the_one_of_ssh_keygen() -> None:
    request = ssh_cert_request.SignRequest.from_request_data(data=GOOD_DATA)

    assert request.fingerprint == FINGERPRINT


def test_the_requester_sends_what_the_approver_accepts() -> None:
    request = ssh_cert_request.SignRequest.from_options(
        # As read from the `.pub` file, with its line end.
        public_key=f"{PUBLIC_KEY}\n",
        machines=("host-a", "host-b"),
        ttl_minutes=15,
        workstation="wks-aaa",
        reason="check disk usage",
    )

    assert request.to_request_data() == GOOD_DATA


def test_the_requester_cannot_build_a_request_the_approver_refuses() -> None:
    with _refused("key id"):
        ssh_cert_request.SignRequest.from_options(
            public_key=PUBLIC_KEY,
            machines=("host-a",),
            ttl_minutes=15,
            workstation="wks-aaa",
            reason="fine\x1b[2Jnot fine",
        )


#: An approval time in a zone that is not UTC.
CET = datetime.timezone(offset=datetime.timedelta(hours=1), name="CET")


def _at(minute: int, second: int, microsecond: int = 0) -> datetime.datetime:
    return datetime.datetime(
        year=2026,
        month=11,
        day=19,
        hour=14,
        minute=minute,
        second=second,
        microsecond=microsecond,
        tzinfo=CET,
    )


class LastStartCase(NamedTuple):
    approved_at: datetime.datetime
    expected: datetime.datetime


#: 5 minutes of wait, 15 of validity, 1 for the clocks.
_LAST_START_CASES: dict[str, LastStartCase] = {
    "approved-on-a-minute": LastStartCase(
        approved_at=_at(minute=0, second=0), expected=_at(minute=21, second=0)
    ),
    "approved-in-a-minute-is-rounded-up": LastStartCase(
        approved_at=_at(minute=0, second=30), expected=_at(minute=22, second=0)
    ),
    "approved-a-microsecond-after-a-minute": LastStartCase(
        approved_at=_at(minute=0, second=0, microsecond=1),
        expected=_at(minute=22, second=0),
    ),
}


@pytest.mark.parametrize(
    argnames="approved_at, expected",
    argvalues=tuple(_LAST_START_CASES.values()),
    ids=tuple(_LAST_START_CASES),
)
def test_the_last_start_adds_the_wait_and_the_validity(
    approved_at: datetime.datetime,
    expected: datetime.datetime,
) -> None:
    request = ssh_cert_request.SignRequest.from_request_data(data=GOOD_DATA)

    last_start = request.last_start(approved_at=approved_at)

    assert last_start == expected
    assert last_start.tzinfo is CET


def _role(**changes: object) -> RoleData:
    return {"allowed_users": "root@host-a,root@host-b"} | changes


def _role_without_principals() -> RoleData:
    return {"key_type": "ca"}


class RoleCase(NamedTuple):
    data: RoleData
    expected: ExpectedOutcome


_ROLE_CASES: dict[str, RoleCase] = {
    "two-machines": RoleCase(data=_role(), expected=_accepted()),
    "one-machine": RoleCase(
        data=_role(allowed_users="root@host-a"), expected=_accepted()
    ),
    # Only a request has a limit on its number of machines.
    "more-machines-than-a-request-names": RoleCase(
        data=_role(allowed_users=_principals(count=40)), expected=_accepted()
    ),
    "principals-as-a-json-list": RoleCase(
        data=_role(allowed_users=["root@host-a", "root@host-b"]),
        expected=_refused("no list of principals"),
    ),
    "every-user": RoleCase(
        data=_role(allowed_users="*"), expected=_refused(r"principal '\*'")
    ),
    "no-principal": RoleCase(
        data=_role(allowed_users=""),
        expected=_refused("no list of principals"),
    ),
    "principals-missing": RoleCase(
        data=_role_without_principals(),
        expected=_refused("no list of principals"),
    ),
    "principal-root": RoleCase(
        data=_role(allowed_users="root@host-a,root"),
        expected=_refused("principal 'root'"),
    ),
    "principal-twice": RoleCase(
        data=_role(allowed_users="root@host-a,root@host-a"),
        expected=_refused("listed twice"),
    ),
}


@pytest.mark.parametrize(
    argnames="data, expected",
    argvalues=tuple(_ROLE_CASES.values()),
    ids=tuple(_ROLE_CASES),
)
def test_role_data(data: RoleData, expected: ExpectedOutcome) -> None:
    with expected:
        ssh_cert_request.SignerRole.from_role_data(data=data)


class MachinesCase(NamedTuple):
    machines: tuple[str, ...]
    #: The machines of the role, or how the machines are refused.
    expected: tuple[str, ...] | ExpectedOutcome


_MACHINES_CASES: dict[str, MachinesCase] = {
    "one-machine": MachinesCase(machines=("host-a",), expected=("host-a",)),
    "sorted": MachinesCase(
        machines=("host-b", "host-c", "host-a"),
        expected=("host-a", "host-b", "host-c"),
    ),
    "a-machine-given-twice": MachinesCase(
        machines=("host-b", "host-a", "host-b"), expected=("host-a", "host-b")
    ),
    "no-machine": MachinesCase(
        machines=(), expected=_refused("would allow no principal")
    ),
    "upper-case": MachinesCase(
        machines=("host-a", "Host-B"),
        expected=_refused("not usable in a principal: Host-B;"),
    ),
    "a-domain-name": MachinesCase(
        machines=("host-a.example",),
        expected=_refused("not usable in a principal: host-a.example;"),
    ),
    "a-principal": MachinesCase(
        machines=("root@host-a",),
        expected=_refused("not usable in a principal: root@host-a;"),
    ),
    "every-machine": MachinesCase(
        machines=("*",), expected=_refused(r"not usable in a principal: \*;")
    ),
    "an-empty-name": MachinesCase(
        machines=("host-a", ""),
        expected=_refused("not usable in a principal"),
    ),
}


@pytest.mark.parametrize(
    argnames="machines, expected",
    argvalues=tuple(_MACHINES_CASES.values()),
    ids=tuple(_MACHINES_CASES),
)
def test_role_from_machines(
    machines: tuple[str, ...],
    expected: tuple[str, ...] | ExpectedOutcome,
) -> None:
    if isinstance(expected, tuple):
        role = ssh_cert_request.SignerRole.from_machines(machines=machines)
        assert role.machines == expected
        return
    with expected:
        ssh_cert_request.SignerRole.from_machines(machines=machines)


def test_the_role_reads_back_as_written() -> None:
    role = ssh_cert_request.SignerRole(machines=("host-a", "host-b"))

    data = role.to_role_data()

    assert ssh_cert_request.SignerRole.from_role_data(data=data) == role


def test_the_role_signs_user_certificates_with_no_option() -> None:
    role = ssh_cert_request.SignerRole(machines=("host-a", "host-b"))

    assert role.to_role_data() == {
        "key_type": "ca",
        "allow_user_certificates": True,
        "allow_host_certificates": False,
        "allow_user_key_ids": True,
        "allowed_user_key_lengths": {"ed25519": 0},
        "default_user": "",
        "allowed_users": "root@host-a,root@host-b",
        "allow_empty_principals": False,
        "ttl": "15m",
        "max_ttl": "60m",
        "default_critical_options": {},
        "allowed_critical_options": "none",
        "default_extensions": {"permit-pty": ""},
        "allowed_extensions": "",
    }


def test_a_certificate_with_the_most_machines_is_one_openssh_accepts() -> None:
    most = ssh_cert_request.SignRequest.MAX_MACHINES

    assert most <= ssh_cert_request.SignRequest.OPENSSH_MAX_PRINCIPALS


def test_the_wait_is_the_ttl_of_the_control_group() -> None:
    policies = resources.files(anchor="toolbelt.vault_policies")
    policy = (policies / "ssh-ai-agents-requester.hcl").read_text()

    ttls = re.findall(
        pattern=r'^\s*ttl\s*=\s*"(\d+)m"$', string=policy, flags=re.MULTILINE
    )

    wait = ssh_cert_request.SignRequest.CONTROL_GROUP_TTL_MINUTES
    assert ttls == [str(wait)]
