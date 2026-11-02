# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The program that the gitolite `post-receive` hook runs.

The program reads the `<oldrev> <newrev> <refname>` lines that git gives
the hook. It sends one change for each updated reference to the PB change
source of the master, over TLS with a private certificate authority. The
shell hook around it buffers the input and retries.
"""

import os
import re
import subprocess
import sys
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Sequence,
)
from pathlib import Path
from typing import Any, NamedTuple, cast

import click
import twisted.internet.interfaces
from twisted.cred import credentials
from twisted.internet import defer, endpoints, task
from twisted.spread import pb

#: The variable in which gitolite gives the user who pushed. A change for
#: a tag uses it as the author.
PUSHER_VARIABLE = "GL_USER"

_ZERO_RE = re.compile(r"^0+$")
_BRANCH_PREFIX = "refs/heads/"
_TAG_PREFIX = "refs/tags/"


@click.command()
@click.option(
    "--master",
    "master",
    required=True,
    help="The master's PB listener, as host:port.",
)
@click.option(
    "--trust-roots",
    required=True,
    type=click.Path(
        exists=True, file_okay=False, readable=True, path_type=Path
    ),
    help=(
        "A directory of PEM certificates to trust, and the only trust "
        "root used: the system store is not consulted."
    ),
)
@click.option("--username", required=True, help="The PB login to use.")
@click.option(
    "--password-file",
    required=True,
    type=click.Path(path_type=Path),
    help=(
        "The file that contains the PB password. The program reads it one "
        "time, at start."
    ),
)
@click.option(
    "--repository",
    required=True,
    help="The repository URL to record on every change.",
)
@click.option("--project", required=True, help="The project to record.")
@click.option(
    "--timeout",
    default=30,
    show_default=True,
    help=(
        "Seconds one delivery may take, from connecting to the last "
        "change acknowledged."
    ),
)
def main(
    master: str,
    trust_roots: Path,
    username: str,
    password_file: Path,
    repository: str,
    project: str,
    timeout: int,
) -> None:
    """Send the pushed references on standard input to the master."""
    password = read_password(password_file)
    changes = list(read_changes(sys.stdin, repository, project))
    if not changes:
        # A deletion, or a reference that is not a branch or a tag. This is
        # not a failure, because the hook must not make a push fail.
        click.echo("no change to send", err=True)
        return
    send(
        changes=changes,
        master=master,
        trust_roots=trust_roots,
        username=username,
        password=password,
        timeout=timeout,
    )


def read_password(path: Path) -> str:
    """Return the password in `path`, without one trailing newline.

    Raises:
        click.ClickException: The file is missing or not readable, or
            the password is empty.
    """
    try:
        password = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as ex:
        raise click.ClickException(
            f"cannot read the password file {path}: {ex}"
        ) from ex
    password = password.removesuffix("\n")
    if not password:
        raise click.ClickException(f"the password file {path} is empty")
    return password


def read_changes(
    stream: Iterable[str], repository: str, project: str
) -> Iterator[dict[str, Any]]:
    """Yield one change for each line of the hook input, in the git order.

    A line that does not have three fields gives no change.
    """
    for line in stream:
        fields = line.split()
        if len(fields) != 3:
            continue
        update = Update(old=fields[0], new=fields[1], ref=fields[2])
        yield from update.to_changes(repository, project)


def send(
    *,
    changes: Sequence[dict[str, Any]],
    master: str,
    trust_roots: Path,
    username: str,
    password: str,
    timeout: int,
) -> None:
    """Send all the changes, then exit the process.

    `task.react` exits with 0 when the delivery succeeds and 1 when it
    fails. The shell hook retries on the exit status. Thus each failure
    must reach `task.react`, and the code must not only log it.
    """
    descriptor = describe_endpoint(master, trust_roots, timeout)

    def react(
        reactor: twisted.internet.interfaces.IReactorCore,
    ) -> defer.Deferred[None]:
        @defer.inlineCallbacks
        def connect() -> Generator[defer.Deferred[Any], Any, Any]:
            factory = pb.PBClientFactory()
            endpoint = endpoints.clientFromString(reactor, descriptor)
            yield endpoint.connect(factory)
            remote = yield factory.login(
                credentials.UsernamePassword(
                    username.encode(), password.encode()
                )
            )
            return remote

        return deliver(
            reactor=cast(twisted.internet.interfaces.IReactorTime, reactor),
            connect=connect,
            changes=changes,
            timeout=timeout,
        )

    task.react(react, [])


def deliver(
    *,
    reactor: twisted.internet.interfaces.IReactorTime,
    connect: Callable[[], defer.Deferred[Any]],
    changes: Sequence[dict[str, Any]],
    timeout: int,
) -> defer.Deferred[None]:
    """Connect, send all the changes, and stop after `timeout` seconds.

    The time limit is on the full delivery and not only on the
    connection. If not, a master that stops after it accepts the
    connection holds the `git push` open. At the time limit, the
    deferred fails with `defer.TimeoutError`.
    """

    @defer.inlineCallbacks
    def run() -> Generator[defer.Deferred[Any], Any, None]:
        remote = yield connect()
        for change in changes:
            yield remote.callRemote("addChange", change)
        remote.broker.transport.loseConnection()

    delivery: defer.Deferred[None] = run()
    return delivery.addTimeout(timeout, reactor)


def describe_endpoint(master: str, trust_roots: Path, timeout: int) -> str:
    """Return the `clientFromString` description of the TLS connection.

    Raises:
        click.ClickException: `master` has no numeric port.
    """
    # `trustRoots` replaces the system trust store. Thus the password goes
    # only to a master with a certificate from the private authority.
    # A colon separates two arguments, thus quote the host and the path.
    host = endpoints.quoteStringArgument(host_of(master))
    roots = endpoints.quoteStringArgument(str(trust_roots))
    return (
        f"tls:host={host}:port={port_of(master)}"
        f":trustRoots={roots}:timeout={timeout}"
    )


def host_of(master: str) -> str:
    """Return the host part of `host:port`.

    An IPv6 address can be in brackets, as in `[::1]:62009`. The result
    does not contain the brackets.
    """
    host = master.rsplit(":", 1)[0]
    if host.startswith("[") and host.endswith("]"):
        return host[1:-1]
    return host


def port_of(master: str) -> str:
    """Return the port part of `host:port`.

    Raises:
        click.ClickException: The value has no numeric port.
    """
    _host, separator, port = master.rpartition(":")
    if not separator or not port.isdigit():
        raise click.ClickException(
            f"--master is {master!r}; it must be host:port, because the "
            "listener is on an allocated port and not a default one"
        )
    return port


class Update(NamedTuple):
    """One line of a `post-receive` hook's standard input."""

    old: str
    new: str
    ref: str

    def to_changes(self, repository: str, project: str) -> list[dict[str, Any]]:
        """Return the change for this update, or no change.

        A deletion, or a reference that is not a branch or a tag, gives no
        change. A change names the new tip and the full reference name.
        """
        if _ZERO_RE.match(self.new):
            # A deletion has no tree to evaluate.
            return []
        if self.ref.startswith(_BRANCH_PREFIX):
            author, comments = describe(self.new)
            files = files_of(self.new)
        elif self.ref.startswith(_TAG_PREFIX):
            # The object can be an annotated tag and not a commit. A git
            # failure here would also stop the branches of the same push.
            author = os.environ.get(PUSHER_VARIABLE, "")
            comments = f"{self.ref} now names {self.new[:12]}"
            files = []
        else:
            # For example `refs/notes/…`.
            return []
        return [
            {
                "src": "git",
                "revision": self.new,
                "branch": self.ref,
                "repository": repository,
                "project": project,
                "who": author,
                "comments": comments,
                "files": files,
            }
        ]


def describe(commit: str) -> tuple[str, str]:
    """Return the author and the message of one commit."""
    output = _git("show", "--no-patch", "--format=%an <%ae>%n%B", commit)
    author, _, comments = output.partition("\n")
    return author.strip(), comments.strip()


def files_of(commit: str) -> list[str]:
    """Return the paths that one commit changed.

    The list is only for a person who reads the change. With `-m`, a
    merge gives the files that it changed. Without it, a merge gives no
    file.
    """
    output = _git(
        "show", "--name-only", "--no-commit-id", "--format=", "-m", commit
    )
    return sorted({line for line in output.splitlines() if line})


def _git(*args: str) -> str:
    """Run a git command in the repository of the hook, and return its output.

    gitolite sets `GIT_DIR`. The error gives the standard error of git,
    because the person who pushed sees only the hook output.

    Raises:
        click.ClickException: The command failed.
    """
    proc = subprocess.run(
        ["git", *args],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"git exited {proc.returncode}"
        raise click.ClickException(f"git {' '.join(args)} failed: {stderr}")
    return proc.stdout
