# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `refs.resolve`, with a double for `git ls-remote`.

`git ls-remote` matches the end of each name, thus a user can push a
reference that also matches a shared reference.
"""

import contextlib
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.common import refs

REPOSITORY = "gitolite@git.example.invalid:louis/clan-destiny"
REF = "refs/heads/wip"
TIP = "a" * 40
OTHER = "b" * 40

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


@dataclass(frozen=True)
class Case:
    returncode: int
    stdout: str
    stderr: str
    expected: ExpectedOutcome
    expected_commit: str | None


_CASES: dict[str, Case] = {
    "tip": Case(
        returncode=0,
        stdout=f"{TIP}\t{REF}\n",
        stderr="",
        expected=contextlib.nullcontext(),
        expected_commit=TIP,
    ),
    # A reference that an owner pushed to match `REF` a second time.
    "tail-match-by-another-owner": Case(
        returncode=0,
        stdout=f"{TIP}\t{REF}\n{OTHER}\trefs/heads/owner-a/refs/heads/wip\n",
        stderr="",
        expected=contextlib.nullcontext(),
        expected_commit=TIP,
    ),
    # Only the reference of the owner matches, thus `REF` does not exist.
    "only-a-tail-match": Case(
        returncode=0,
        stdout=f"{OTHER}\trefs/heads/owner-a/refs/heads/wip\n",
        stderr="",
        expected=pytest.raises(refs.ResolutionError, match="does not exist"),
        expected_commit=None,
    ),
    "reference-does-not-exist": Case(
        returncode=2,
        stdout="",
        stderr="",
        expected=pytest.raises(refs.ResolutionError, match="does not exist"),
        expected_commit=None,
    ),
    "remote-unreachable": Case(
        returncode=128,
        stdout="",
        stderr="fatal: Could not read from remote repository.",
        expected=pytest.raises(
            refs.ResolutionError, match="Could not read from remote"
        ),
        expected_commit=None,
    ),
    "not-a-commit-id": Case(
        returncode=0,
        stdout=f"ref: refs/heads/wip\t{REF}\n",
        stderr="",
        expected=pytest.raises(
            refs.ResolutionError, match="not a\ncommit id|not a commit"
        ),
        expected_commit=None,
    ),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    result: Case = request.param
    return result


@pytest.fixture
def ls_remote(case: Case) -> list[list[str]]:
    recorded: list[list[str]] = []

    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        recorded.append(list(argv))
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=case.returncode,
            stdout=case.stdout,
            stderr=case.stderr,
        )

    expect(subprocess).run.and_return_result_of(run).once()
    return recorded


def test_resolve(case: Case, ls_remote: list[list[str]]) -> None:
    with case.expected:
        assert _resolve() == case.expected_commit

    # With `--exit-code`, git exits with status 2 when no reference matches.
    assert ls_remote == [["git", "ls-remote", "--exit-code", REPOSITORY, REF]]


def test_resolve_times_out() -> None:
    """A remote that does not answer causes a `ResolutionError`."""

    def run(argv: Sequence[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=15)

    expect(subprocess).run.and_return_result_of(run).once()
    with pytest.raises(refs.ResolutionError, match="did not answer"):
        _resolve()


def _resolve() -> str:
    return refs.resolve(repository=REPOSITORY, ref=REF, timeout_sec=15)
