# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `clan-destiny-eval-jobs` program, the client of the evaluator.

The evaluation step runs this program on the build host, because the
socket is only there. The program writes each response to standard output
as one JSON line, and exits with 0 if the evaluation finished.
"""

import sys
from pathlib import Path

import click

from clan_destiny.buildbot.evaluator import (
    client as evaluator_client,
)


@click.command()
@click.option(
    "--socket",
    "socket_path",
    required=True,
    type=click.Path(path_type=Path),
    help="The evaluator's unix socket.",
)
@click.option(
    "--ref",
    required=True,
    help=(
        "The full reference name to evaluate. The evaluator resolves it "
        "to a commit itself; no commit is sent."
    ),
)
@click.option(
    "--machine",
    "machines",
    required=True,
    multiple=True,
    help="A machine to evaluate. Repeatable: one run covers them all.",
)
@click.option(
    "--timeout",
    required=True,
    type=float,
    help=(
        "How long the whole answer may take, in seconds. It must outlast "
        "the evaluator's own deadline, or a slow evaluation arrives here "
        "as a timeout instead of its structured failure; the "
        "orchestrator passes the figure Nix rendered for both."
    ),
)
def main(
    socket_path: Path,
    ref: str,
    machines: tuple[str, ...],
    timeout: float,
) -> None:
    """Evaluate REF and write each record to standard output."""
    client = evaluator_client.Client(socket_path, timeout)
    try:
        for message in client.evaluate(ref, machines):
            sys.stdout.write(message.to_line().decode("utf-8"))
            sys.stdout.flush()
    except evaluator_client.Error as ex:
        raise click.ClickException(str(ex)) from ex
