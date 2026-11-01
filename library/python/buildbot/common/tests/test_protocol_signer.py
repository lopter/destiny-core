# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the messages of the signer.

The signer must refuse a request with an unknown field, a commit field
included.
"""

import contextlib
import json
from dataclasses import dataclass

import pytest
from clan_destiny.common import netstrings

from clan_destiny.buildbot.common import wire
from clan_destiny.buildbot.common.protocol import signer as protocol

COMMIT = "a" * 40
MACHINE = "nsrv-aaa-shared"
TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-{MACHINE}-25.11"

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


@dataclass(frozen=True)
class Case:
    request: dict[str, object]
    expected: ExpectedOutcome


_CASES: dict[str, Case] = {
    "sign": Case(
        request={
            "v": 1,
            "op": "sign",
            "ref": "refs/heads/wip",
            "machine": MACHINE,
            "toplevel": TOPLEVEL,
        },
        expected=contextlib.nullcontext(),
    ),
    # With a commit, the caller selects the evaluation that the signer uses.
    "sign-naming-a-commit": Case(
        request={
            "v": 1,
            "op": "sign",
            "ref": "refs/heads/wip",
            "commit": COMMIT,
            "machine": MACHINE,
            "toplevel": TOPLEVEL,
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    # The caller cannot select a policy.
    "sign-naming-a-policy": Case(
        request={
            "v": 1,
            "op": "sign",
            "ref": "refs/heads/wip",
            "machine": MACHINE,
            "toplevel": TOPLEVEL,
            "policy": "admin",
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "unknown-operation": Case(
        request={"v": 1, "op": "evaluate", "ref": "refs/heads/wip"},
        expected=pytest.raises(wire.DecodeError),
    ),
    # A short name makes the policy rules ambiguous.
    "short-reference-name": Case(
        request={
            "v": 1,
            "op": "sign",
            "ref": "wip",
            "machine": MACHINE,
            "toplevel": TOPLEVEL,
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "a-path-outside-the-store": Case(
        request={
            "v": 1,
            "op": "sign",
            "ref": "refs/heads/wip",
            "machine": MACHINE,
            "toplevel": "/tmp/nixos-system-nsrv-aaa-shared-25.11",
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "wrong-protocol-version": Case(
        request={
            "v": 2,
            "op": "sign",
            "ref": "refs/heads/wip",
            "machine": MACHINE,
            "toplevel": TOPLEVEL,
        },
        expected=pytest.raises(wire.DecodeError),
    ),
}


@pytest.mark.parametrize("case", tuple(_CASES.values()), ids=tuple(_CASES))
def test_decode_request(case: Case) -> None:
    with case.expected:
        protocol.decode_request(json.dumps(case.request).encode())


def test_an_oversized_request_is_refused_unparsed() -> None:
    """The session refuses a request from its length prefix."""
    # The test does not use the reader. It gives the prefix to `recv`.
    session = wire.RequestSession(lambda _size: b"")
    session.recv(b"%d:" % (wire.MAX_REQUEST_BYTES + 32))
    with pytest.raises(
        netstrings.errors.Overflow, match="this session accepts"
    ):
        list(session.decode_all())


def test_the_answer_names_the_commit_the_signer_resolved() -> None:
    """The answer contains the commit that the signer resolved."""
    decoded = json.loads(
        protocol.SignDone(
            commit=COMMIT,
            toplevel=TOPLEVEL,
            key_names=("clan-admin-1",),
        ).model_dump_json()
    )
    assert decoded["kind"] == "sign-done"
    assert decoded["commit"] == COMMIT


def test_a_failure_is_recognised_by_its_kind() -> None:
    """A `Failure` decodes as a `Failure`, and not as a `SignDone`."""
    received = protocol.decode_response(
        protocol.Failure(error="nope").model_dump_json().encode()
    )
    assert isinstance(received, protocol.Failure)
    assert received.error == "nope"
