# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The command line of the vars gate, for an operator.

The command evaluates the metadata itself. It writes a JSON object that
maps each machine to its problems. Stale vars do not change the exit
status: the status is not zero only when the check could not run.
"""

import json
import sys
from pathlib import Path

import click

from clan_destiny.buildbot.vars_gate import gate


@click.command()
@click.option(
    "--source",
    required=True,
    # Without `exists`, a wrong path gives an empty tree, and the check
    # reports each machine as broken.
    type=click.Path(
        exists=True, file_okay=False, readable=True, path_type=Path
    ),
    help="The store path of the flake source whose files are checked.",
)
@click.option(
    "--flake",
    help=(
        "The flake reference the generator metadata is evaluated from. "
        "Defaults to the source itself; pass the commit's own reference "
        "to evaluate exactly what the pipeline evaluated."
    ),
)
@click.option(
    "--machine",
    "machines",
    required=True,
    multiple=True,
    help=(
        "A machine to check. Repeatable: one evaluation covers every "
        "machine given, and shared generators are compared across them."
    ),
)
@click.option(
    "--timeout",
    "timeout_sec",
    default=1800.0,
    show_default=True,
    type=float,
    help="How long the evaluation of the generators may take, in seconds.",
)
def main(
    source: Path,
    flake: str | None,
    machines: tuple[str, ...],
    timeout_sec: float,
) -> None:
    """Report, per machine, why its vars are not current."""
    try:
        verdicts = gate.check_machines(
            flake=flake or f"path:{source}",
            source=source,
            machines=machines,
            timeout_sec=timeout_sec,
        )
    except gate.GateError as ex:
        raise click.ClickException(str(ex)) from ex
    report = {verdict.machine: list(verdict.problems) for verdict in verdicts}
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
