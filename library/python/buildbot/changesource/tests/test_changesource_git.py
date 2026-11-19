# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the hook client, with doubles for git and no reactor.

The tests do not call `send`, because `task.react` exits the process.
"""

import io
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple, cast

import pytest
from click.testing import CliRunner
from dobles import expect  # type: ignore[import-untyped]
from twisted.internet import defer, endpoints, task
from twisted.internet.interfaces import IReactorTime
from twisted.python import failure

from clan_destiny.buildbot.changesource import git

ZERO = "0" * 40
OLD = "a" * 40
NEW = "b" * 40
REPOSITORY = "gitolite@forge:clan-destiny"
PROJECT = "clan-destiny"
AUTHOR = "Someone <someone@example.org>"
MESSAGE = "a commit message"


@pytest.fixture(autouse=True)
def _git_describes_no_commit() -> None:
    """Fail a test that runs `describe` or `files_of` and does not expect it.

    A test that runs them calls `_expect_git_calls`: an expectation with
    the commit gets the calls for that commit.
    """
    expect(git).describe.never()
    expect(git).files_of.never()


def _expect_git_calls(times: int, commit: str) -> None:
    """Replace the git commands of `describe` and `files_of` for `commit`."""
    expect(git).describe.with_args(commit).and_return(
        (AUTHOR, MESSAGE)
    ).exactly(times)
    expect(git).files_of.with_args(commit).and_return(["flake.nix"]).exactly(
        times
    )


class PortCase(NamedTuple):
    master: str
    #: The host, or None when `port_of` must refuse the value.
    host: str | None
    #: The port, or None when `port_of` must refuse the value.
    port: str | None


_PORT_CASES: dict[str, PortCase] = {
    "host and port": PortCase("forge.example:62009", "forge.example", "62009"),
    "an address with a port": PortCase("10.0.0.1:62009", "10.0.0.1", "62009"),
    "an IPv6 address in brackets": PortCase(
        "[fd00::1]:62009", "fd00::1", "62009"
    ),
    "no port": PortCase("forge.example", None, None),
    "an empty port": PortCase("forge.example:", None, None),
    "a named port": PortCase("forge.example:buildbot", None, None),
}


@pytest.mark.parametrize(
    ("master", "host", "port"),
    [pytest.param(*case, id=name) for name, case in _PORT_CASES.items()],
)
def test_the_master_address_is_parsed_rather_than_trusted(
    master: str, host: str | None, port: str | None
) -> None:
    if port is None:
        with pytest.raises(Exception, match="must be host:port"):
            git.port_of(master)
        return
    assert git.port_of(master) == port
    assert git.host_of(master) == host


@pytest.mark.parametrize(
    ("master", "trust_roots", "host"),
    [
        pytest.param(
            "forge.example:62009", "/etc/ca", "forge.example", id="plain"
        ),
        pytest.param("[fd00::1]:62009", "/etc/ca", "fd00::1", id="ipv6"),
        pytest.param(
            "forge.example:62009", "/etc/c:a\\b", "forge.example", id="path"
        ),
    ],
)
def test_the_endpoint_keeps_each_argument_whole(
    master: str, trust_roots: str, host: str
) -> None:
    """A colon or a backslash in the host or the path stays in its value."""
    description = git.describe_endpoint(master, Path(trust_roots), 30)

    # `_parse` is the parser of `clientFromString`.
    args, kwargs = endpoints._parse(description)  # type: ignore[no-untyped-call]
    assert args == ["tls"]
    assert kwargs == {
        "host": host,
        "port": "62009",
        "trustRoots": trust_roots,
        "timeout": "30",
    }


class UpdateCase(NamedTuple):
    update: git.Update
    #: Whether the update gives a change.
    sent: bool
    #: The number of calls to `describe`, and also to `files_of`.
    git_calls: int


_UPDATE_CASES: dict[str, UpdateCase] = {
    "a fast-forward sends its new tip": UpdateCase(
        update=git.Update(old=OLD, new=NEW, ref="refs/heads/wip"),
        sent=True,
        git_calls=1,
    ),
    "a new branch sends its tip and not its history": UpdateCase(
        update=git.Update(old=ZERO, new=NEW, ref="refs/heads/owner-a/wip"),
        sent=True,
        git_calls=1,
    ),
    "a force-push sends its new tip": UpdateCase(
        update=git.Update(old=NEW, new=OLD, ref="refs/heads/wip"),
        sent=True,
        git_calls=1,
    ),
    "a tag is sent under its full name": UpdateCase(
        update=git.Update(old=ZERO, new=NEW, ref="refs/tags/wip"),
        sent=True,
        git_calls=0,
    ),
    "a deletion sends nothing": UpdateCase(
        update=git.Update(old=OLD, new=ZERO, ref="refs/heads/wip"),
        sent=False,
        git_calls=0,
    ),
    "a reference that is neither sends nothing": UpdateCase(
        update=git.Update(old=OLD, new=NEW, ref="refs/notes/commits"),
        sent=False,
        git_calls=0,
    ),
}


@pytest.mark.parametrize(
    ("case",),
    [pytest.param(case, id=name) for name, case in _UPDATE_CASES.items()],
)
def test_what_one_hook_line_becomes(case: UpdateCase) -> None:
    _expect_git_calls(times=case.git_calls, commit=case.update.new)
    changes = case.update.to_changes(REPOSITORY, PROJECT)

    if not case.sent:
        assert changes == []
        return
    (change,) = changes
    assert change["branch"] == case.update.ref
    assert change["revision"] == case.update.new
    assert change["repository"] == REPOSITORY
    assert change["project"] == PROJECT
    assert change["src"] == "git"
    assert "properties" not in change


def test_a_branch_names_the_tip_commit_s_author() -> None:
    _expect_git_calls(times=1, commit=NEW)
    (change,) = git.Update(old=OLD, new=NEW, ref="refs/heads/wip").to_changes(
        REPOSITORY, PROJECT
    )
    assert change["who"] == AUTHOR
    assert change["comments"] == MESSAGE
    assert change["files"] == ["flake.nix"]


def test_a_tag_asks_git_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a tag uses the gitolite user and does not call git."""
    monkeypatch.setenv(git.PUSHER_VARIABLE, "owner-a")
    expect(git).describe.never()
    expect(git).files_of.never()
    (change,) = git.Update(old=ZERO, new=NEW, ref="refs/tags/v1").to_changes(
        REPOSITORY, PROJECT
    )
    assert change["who"] == "owner-a"
    assert change["files"] == []


class StdinCase(NamedTuple):
    stdin: str
    #: The full reference name of each expected change, in order.
    branches: list[str]
    #: The number of calls to `describe`, and also to `files_of`.
    git_calls: int


_STDIN_CASES: dict[str, StdinCase] = {
    "one reference": StdinCase(
        f"{OLD} {NEW} refs/heads/wip\n", ["refs/heads/wip"], git_calls=1
    ),
    "two references in one push": StdinCase(
        f"{OLD} {NEW} refs/heads/wip\n{ZERO} {NEW} refs/tags/v1\n",
        ["refs/heads/wip", "refs/tags/v1"],
        git_calls=1,
    ),
    # A retry of a push with no update reads an empty buffer.
    "nothing at all": StdinCase("", [], git_calls=0),
    "a blank line": StdinCase("\n", [], git_calls=0),
    # The hook ignores a bad line, because it must not make a push fail.
    "a line with two fields": StdinCase(f"{OLD} {NEW}\n", [], git_calls=0),
    "a line with four fields": StdinCase(
        f"{OLD} {NEW} refs/heads/wip extra\n", [], git_calls=0
    ),
}


@pytest.mark.parametrize(
    ("stdin", "branches", "git_calls"),
    [pytest.param(*case, id=name) for name, case in _STDIN_CASES.items()],
)
def test_which_lines_of_standard_input_become_changes(
    stdin: str, branches: list[str], git_calls: int
) -> None:
    """Check which input lines give a change, through `to_changes`."""
    _expect_git_calls(times=git_calls, commit=NEW)
    changes = list(git.read_changes(io.StringIO(stdin), REPOSITORY, PROJECT))

    assert [change["branch"] for change in changes] == branches


class _Remote:
    """A double of a master after the login. The test gives the answers."""

    def __init__(self, answer: Callable[[], defer.Deferred[None]]) -> None:
        self._answer = answer
        self.sent: list[dict[str, Any]] = []
        self.broker = types.SimpleNamespace(
            transport=types.SimpleNamespace(loseConnection=lambda: None)
        )

    def callRemote(
        self, method: str, change: dict[str, Any]
    ) -> defer.Deferred[None]:
        assert method == "addChange"
        self.sent.append(change)
        return self._answer()


def test_every_change_is_delivered_within_the_deadline() -> None:
    clock = task.Clock()
    remote = _Remote(lambda: defer.succeed(None))
    outcome: list[Any] = []
    git.deliver(
        reactor=cast(IReactorTime, clock),
        connect=lambda: defer.succeed(remote),
        changes=[{"revision": NEW}, {"revision": OLD}],
        timeout=10,
    ).addBoth(outcome.append)
    assert outcome == [None]
    assert [change["revision"] for change in remote.sent] == [NEW, OLD]


def test_a_master_that_stops_answering_cannot_hold_a_push() -> None:
    """Check that the time limit also applies to `addChange`."""
    clock = task.Clock()
    remote = _Remote(defer.Deferred)
    outcome: list[Any] = []
    git.deliver(
        reactor=cast(IReactorTime, clock),
        connect=lambda: defer.succeed(remote),
        changes=[{"revision": NEW}],
        timeout=10,
    ).addBoth(outcome.append)
    clock.advance(9)
    assert not outcome
    clock.advance(1)
    (reason,) = outcome
    assert isinstance(reason, failure.Failure)
    assert isinstance(reason.value, defer.TimeoutError)


class PasswordCase(NamedTuple):
    #: The bytes of the password file, or None for no file.
    contents: bytes | None
    #: The password, or None when `read_password` must refuse the file.
    password: str | None


_PASSWORD_CASES: dict[str, PasswordCase] = {
    "a password without a newline": PasswordCase(b"secret", "secret"),
    "one trailing newline is removed": PasswordCase(b"secret\n", "secret"),
    "only one trailing newline is removed": PasswordCase(
        b"secret\n\n", "secret\n"
    ),
    "a carriage return is kept": PasswordCase(b"secret\r\n", "secret\r"),
    "an empty file": PasswordCase(b"", None),
    "a file with only a newline": PasswordCase(b"\n", None),
    "a file that is not UTF-8": PasswordCase(b"\xff", None),
    "no file": PasswordCase(None, None),
}


@pytest.mark.parametrize(
    ("contents", "password"),
    [pytest.param(*case, id=name) for name, case in _PASSWORD_CASES.items()],
)
def test_what_the_password_file_gives(
    tmp_path: Path, contents: bytes | None, password: str | None
) -> None:
    path = tmp_path / "password"
    if contents is not None:
        path.write_bytes(contents)
    if password is None:
        with pytest.raises(Exception, match="password file"):
            git.read_password(path)
        return
    assert git.read_password(path) == password


def test_an_unreadable_password_file_is_refused(tmp_path: Path) -> None:
    """Check the error for a directory, which `open` cannot read."""
    with pytest.raises(Exception, match="cannot read the password file"):
        git.read_password(tmp_path)


def _run_main(
    tmp_path: Path, password_file: Path | None, stdin: str = ""
) -> Any:
    args = [
        "--master",
        "forge.example:62009",
        "--trust-roots",
        str(tmp_path),
        "--username",
        "change-source",
        "--repository",
        REPOSITORY,
        "--project",
        PROJECT,
    ]
    if password_file is not None:
        args += ["--password-file", str(password_file)]
    return CliRunner().invoke(git.main, args, input=stdin)


def test_main_reads_the_password_before_standard_input(
    tmp_path: Path,
) -> None:
    """A missing file stops the program, also when there is no change."""
    expect(git).send.never()
    result = _run_main(tmp_path, tmp_path / "missing")
    assert result.exit_code != 0
    assert "cannot read the password file" in result.output


def test_main_sends_with_the_password_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / "password"
    path.write_text("secret\n")
    sent: list[dict[str, Any]] = []
    _expect_git_calls(times=1, commit=NEW)
    expect(git).send.and_return_result_of(
        lambda **kwargs: sent.append(kwargs)
    ).once()
    result = _run_main(tmp_path, path, f"{OLD} {NEW} refs/heads/wip\n")
    assert result.exit_code == 0, result.output
    (call,) = sent
    assert call["password"] == "secret"


def test_main_needs_a_password_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment does not give the password."""
    monkeypatch.setenv("BUILDBOT_PB_PASSWORD", "secret")
    expect(git).send.never()
    result = _run_main(tmp_path, None, f"{OLD} {NEW} refs/heads/wip\n")
    assert result.exit_code != 0
    assert "--password-file" in result.output
