# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The forced command of the ssh key of the signer on the build host.

It accepts `nix-daemon --stdio`, for an `ssh-ng://` store, and
`read-record <commit>`. It refuses all other commands. No signing key is
on the build host, because a compromised orchestrator can run commands
there.
"""

import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, NoReturn, TextIO

from clan_destiny.buildbot.common import records

#: The command that the signer sends to read a record.
READ_RECORD = "read-record"

#: The record exists, but this host cannot read it.
EXIT_UNREADABLE = 1
#: The command is not one of the two allowed commands.
EXIT_REFUSED = 2
#: No record of the commit exists. This is not a failure: the signer
#: reports a reference that moved.
EXIT_NO_RECORD = 3
#: The maximum size of a record that the signer reads.
MAX_RECORD_BYTES = 64 * 1024

_COMMIT = re.compile(r"[0-9a-f]{40}")


def main(records_dir: Path, nix_daemon: Path) -> NoReturn:
    status = dispatch(
        os.environ.get("SSH_ORIGINAL_COMMAND"),
        records_dir=records_dir,
        nix_daemon=nix_daemon,
        stdout=sys.stdout.buffer,
        stderr=sys.stderr,
    )
    sys.exit(status)


def dispatch(
    original_command: str | None,
    *,
    records_dir: Path,
    nix_daemon: Path,
    stdout: BinaryIO,
    stderr: TextIO,
    execv: Callable[[str, list[str]], NoReturn] = os.execv,
) -> int:
    """Answer one ssh session, or replace this process with the daemon.

    The function compares the words, and does not parse them. ssh joins
    the arguments of the client with single spaces. The `restrict` option
    of the key disables the terminal and the forwarding.

    Returns:
        The exit status of the session.
    """
    match (original_command or "").split(" "):
        case ["nix-daemon", "--stdio"] as argv:
            # The pattern matches only these two words. Thus the client
            # cannot add an option to the pinned daemon.
            execv(str(nix_daemon), argv)
        case [verb, commit] if verb == READ_RECORD:
            return _read_record(commit, records_dir, stdout, stderr)
        case _:
            stderr.write(
                f"refused: {original_command!r} is not a request this key "
                "may make (allowed: 'nix-daemon --stdio', "
                f"'{READ_RECORD} <commit>')\n"
            )
            return EXIT_REFUSED


def _read_record(
    commit: str, records_dir: Path, stdout: BinaryIO, stderr: TextIO
) -> int:
    if not _COMMIT.fullmatch(commit):
        stderr.write(f"refused: {commit!r} is not a commit id\n")
        return EXIT_REFUSED
    try:
        evaluation = records.Store(records_dir).get(commit)
    except (records.Error, ValueError) as ex:
        stderr.write(f"the record of {commit} cannot be read: {ex}\n")
        return EXIT_UNREADABLE
    if evaluation is None:
        stderr.write(f"no evaluation of {commit} is on record\n")
        return EXIT_NO_RECORD
    stdout.write(evaluation.model_dump_json().encode())
    stdout.flush()
    return 0
