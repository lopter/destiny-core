# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the `evaluate` request and the four responses of the evaluator."""

import contextlib
import json
from dataclasses import dataclass

import pytest
from clan_destiny.common import netstrings

from clan_destiny.buildbot.common import wire
from clan_destiny.buildbot.common.protocol import evaluator as protocol

COMMIT = "a" * 40
MACHINE = "nsrv-aaa-shared"
TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-{MACHINE}-25.11"
SOURCE = f"/nix/store/{'1' * 32}-source"
DRV = f"/nix/store/{'2' * 32}-nixos-system-{MACHINE}-25.11.drv"

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


@dataclass(frozen=True)
class Case:
    request: dict[str, object]
    expected: ExpectedOutcome


_CASES: dict[str, Case] = {
    "evaluate": Case(
        request={
            "v": 1,
            "op": "evaluate",
            "ref": "refs/heads/wip",
            "machines": [MACHINE],
        },
        expected=contextlib.nullcontext(),
    ),
    # With a commit, the caller selects the commit that the evaluator uses.
    "evaluate-naming-a-commit": Case(
        request={
            "v": 1,
            "op": "evaluate",
            "ref": "refs/heads/wip",
            "machines": [MACHINE],
            "commit": COMMIT,
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "unknown-operation": Case(
        request={"v": 1, "op": "sign", "ref": "refs/heads/wip"},
        expected=pytest.raises(wire.DecodeError),
    ),
    "short-reference-name": Case(
        request={
            "v": 1,
            "op": "evaluate",
            "ref": "wip",
            "machines": [MACHINE],
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "evaluate-with-no-machine": Case(
        request={
            "v": 1,
            "op": "evaluate",
            "ref": "refs/heads/wip",
            "machines": [],
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    # The evaluator puts the machine name into a Nix expression. Only the
    # pattern makes that safe.
    "machine-name-with-an-expression-in-it": Case(
        request={
            "v": 1,
            "op": "evaluate",
            "ref": "refs/heads/wip",
            "machines": ['a"; x = import <nixpkgs> {}; "'],
        },
        expected=pytest.raises(wire.DecodeError),
    ),
    "wrong-protocol-version": Case(
        request={
            "v": 2,
            "op": "evaluate",
            "ref": "refs/heads/wip",
            "machines": [MACHINE],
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


@pytest.mark.parametrize(
    "message",
    [
        protocol.JobRecord(
            commit=COMMIT,
            source_path=SOURCE,
            machine=MACHINE,
            drv_path=DRV,
            out_path=TOPLEVEL,
            cache_status=protocol.CacheStatus.NOT_BUILT,
            vars=protocol.VarsVerdict(),
        ),
        protocol.JobError(
            commit=COMMIT,
            source_path=SOURCE,
            attr="broken",
            error="error: nope",
        ),
    ],
    ids=["job", "job-error"],
)
def test_every_record_repeats_the_commit_and_the_source(
    message: protocol.JobRecord | protocol.JobError,
) -> None:
    """Each record has the commit and the source path."""
    decoded = json.loads(message.model_dump_json())
    assert decoded["commit"] == COMMIT
    assert decoded["source_path"] == SOURCE


def test_a_record_carries_no_nix_eval_jobs_array() -> None:
    """A record has only its own fields, and not `neededBuilds`."""
    decoded = json.loads(
        protocol.JobRecord(
            commit=COMMIT,
            source_path=SOURCE,
            machine=MACHINE,
            drv_path=DRV,
            out_path=TOPLEVEL,
            cache_status=protocol.CacheStatus.LOCAL,
            vars=protocol.VarsVerdict(),
        ).model_dump_json()
    )
    assert set(decoded) == {
        "kind",
        "commit",
        "source_path",
        "machine",
        "drv_path",
        "out_path",
        "cache_status",
        "vars",
    }


def _job(verdict: protocol.VarsVerdict) -> protocol.JobRecord:
    return protocol.JobRecord(
        commit=COMMIT,
        source_path=SOURCE,
        machine=MACHINE,
        drv_path=DRV,
        out_path=TOPLEVEL,
        cache_status=protocol.CacheStatus.NOT_BUILT,
        vars=verdict,
    )


def test_a_long_vars_report_still_fits_one_line() -> None:
    """A long list of problems is cut, and the record fits in one line."""
    problems = [
        f"generator-{index}/secret: /nix/store/{'3' * 32}-source/vars/"
        f"per-machine/{MACHINE}/generator-{index}/secret/secret is missing"
        for index in range(200)
    ]
    verdict = protocol.VarsVerdict.from_problems(problems)
    assert 0 < len(verdict.problems) < len(problems)
    assert verdict.problems[-1].startswith(
        f"[{len(problems) - len(verdict.problems) + 1} more"
    )
    assert verdict.problems[:-1] == tuple(problems[: len(verdict.problems) - 1])
    assert _job(verdict).line_fits()


def test_a_gate_that_did_not_run_is_not_a_clean_verdict() -> None:
    verdict = protocol.VarsVerdict.from_error("x" * 100_000)
    assert not verdict.ok
    assert verdict.problems == ()
    assert _job(verdict).line_fits()
    assert protocol.VarsVerdict().ok


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            protocol.EvaluateDone(
                commit=COMMIT, source_path=SOURCE, jobs=3, errors=1
            ).model_dump_json(),
            protocol.EvaluateDone,
        ),
        (
            protocol.Failure(error="nope").model_dump_json(),
            protocol.Failure,
        ),
    ],
    ids=["evaluate-done", "failure"],
)
def test_a_terminal_message_is_recognised_by_its_kind(
    payload: str, expected: type[wire.Response]
) -> None:
    """`decode_response` returns the correct type for each last message.

    The payload has no framing, as `decode_response` expects.
    """
    assert isinstance(protocol.decode_response(payload.encode()), expected)


def test_fleet_conflicts_on_evaluate_done_fit_one_line() -> None:
    """The line fits with the longest two lists of `evaluate-done`."""
    unrequested = [f"nsrv-aaa-added-{index}" for index in range(100)]
    conflicts = [
        f"generator-{index}: the shared generator is defined differently "
        "across machines (a; b), so its files can be current for only one "
        "definition"
        for index in range(100)
    ]
    done = protocol.EvaluateDone(
        commit=COMMIT,
        source_path=SOURCE,
        jobs=8,
        errors=0,
        shared_vars_problems=wire.clamp_items(
            conflicts, protocol.MAX_SHARED_VARS_BYTES
        ),
        unrequested_machines=wire.clamp_items(
            unrequested, protocol.MAX_UNREQUESTED_BYTES
        ),
    )
    assert 1 < len(done.shared_vars_problems) < len(conflicts)
    assert 1 < len(done.unrequested_machines) < len(unrequested)
    assert done.line_fits()
    empty = protocol.EvaluateDone(
        commit=COMMIT, source_path=SOURCE, jobs=1, errors=0
    )
    assert empty.shared_vars_problems == ()
    assert empty.unrequested_machines == ()


def test_a_record_with_no_verdict_is_a_gate_that_did_not_run() -> None:
    """A record from an older evaluator has a verdict that stops the deploy."""
    record = protocol.decode_response(
        json.dumps(
            {
                "kind": "job",
                "commit": COMMIT,
                "source_path": SOURCE,
                "machine": MACHINE,
                "drv_path": DRV,
                "out_path": TOPLEVEL,
                "must_build": True,
            }
        ).encode()
    )
    assert isinstance(record, protocol.JobRecord)
    assert not record.vars.ok
    assert record.vars.error is not None
    assert record.vars.problems == ()


def test_an_error_with_no_absent_mark_is_not_an_absent_machine() -> None:
    """An error from an older evaluator still gets its failed build."""
    record = protocol.decode_response(
        json.dumps(
            {
                "kind": "job-error",
                "commit": COMMIT,
                "source_path": SOURCE,
                "attr": MACHINE,
                "error": f"error: attribute '{MACHINE}' missing",
            }
        ).encode()
    )
    assert isinstance(record, protocol.JobError)
    assert not record.absent
