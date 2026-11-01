# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `check-agents` command: find the deploy agents that lack a live key.

A machine and a zone receiver get their accepted keys from their own
configuration. A machine that was off during a deployment keeps the old
keys. Thus, before you retire a key, make sure that all agents accept
the new key. The command pings each agent with the deploy key of the
master, and changes nothing.
"""

import subprocess
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import click
from clan_destiny.deploy_agent import protocol as deploy_protocol

from clan_destiny.buildbot.master import settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    settings as codebase_settings,
)
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    tables,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils

#: Run an argv with a request on stdin, and return the exit status,
#: stdout and stderr.
type Runner = Callable[[Sequence[str], str], tuple[int, str, str]]


@dataclass(frozen=True)
class Finding:
    """The result of the check for one machine."""

    machine: str
    #: None if the agent accepts all of its live keys.
    problem: str | None


def expected_keys(machine: str) -> frozenset[str]:
    """Return the live key names of the policies that sign for `machine`."""
    return frozenset(
        name
        for policy in tables.SigningPolicies.covering(machine)
        for name in policy.key_names
    )


def zone_tables() -> dict[str, dict[str, frozenset[str]]]:
    """Return the live keys of each machine, by zone receiver."""
    tables_by_receiver: dict[str, dict[str, frozenset[str]]] = {}
    for machine, _entry in tables.Ownership.built():
        receiver = tables.Ownership.zone_of(machine).receiver
        tables_by_receiver.setdefault(receiver, {})[machine] = expected_keys(
            machine
        )
    return tables_by_receiver


def check(runner: Runner) -> Iterator[Finding]:
    """Ping each built machine, and yield one finding for each.

    Args:
        runner: The function that runs the ssh command.
    """
    identity = codebase_settings.current().deploy.master
    request = deploy_protocol.PingRequest().to_line() + "\n"
    zones = zone_tables()
    for machine, entry in tables.Ownership.built():
        argv = steps_utils.ssh_command(
            entry.target,
            identity=str(identity.identity_path),
            known_hosts=str(identity.known_hosts_path),
        )
        status, stdout, stderr = runner(argv, request)
        zone = zones.pop(machine, None)
        yield Finding(machine, _problem(machine, zone, status, stdout, stderr))
    # Report a receiver that is not a built machine. The loop above did
    # not check its zone table.
    for receiver in sorted(zones):
        yield Finding(
            receiver,
            "is a zone receiver but not a built machine, so its zone "
            "table was not checked",
        )


def _problem(
    machine: str,
    zone: dict[str, frozenset[str]] | None,
    status: int,
    stdout: str,
    stderr: str,
) -> str | None:
    """Return the problems in the reply of `machine`, or None."""
    if status != 0:
        reason = stderr.strip().splitlines()[-1:] or [f"exit {status}"]
        return f"no answer: {reason[0]}"
    try:
        result = deploy_protocol.find_result(stdout)
    except deploy_protocol.DecodeError as ex:
        return f"no reply: {ex}"
    if not isinstance(result, deploy_protocol.PingResult):
        return f"answered {result.op} to a probe"
    if result.machine != machine:
        return f"answered as {result.machine}"
    if result.accepted_keys is None:
        return "does not report the keys it accepts; deploy a newer agent"
    problems = []
    missing = sorted(expected_keys(machine) - set(result.accepted_keys))
    if missing:
        problems.append(f"does not accept {', '.join(missing)}")
    if zone is not None:
        problems.extend(_zone_problems(zone, result.zone_accepted_keys))
    return "; ".join(problems) or None


def _zone_problems(
    expected: dict[str, frozenset[str]],
    reported: dict[str, tuple[str, ...]] | None,
) -> Iterator[str]:
    """Yield the keys that the zone table of a receiver does not have."""
    if reported is None:
        yield "does not report its zone table; deploy a newer agent"
        return
    for machine, keys in sorted(expected.items()):
        if machine not in reported:
            yield f"does not root for {machine}"
            continue
        missing = sorted(keys - set(reported[machine]))
        if missing:
            yield f"roots {machine} without {', '.join(missing)}"


def run_ssh(argv: Sequence[str], request: str) -> tuple[int, str, str]:
    """Run `argv` with `request` on stdin. This is the default `Runner`."""
    proc = subprocess.run(
        list(argv),
        input=request,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


@click.command()
@click.option(
    "--settings",
    "settings_path",
    required=True,
    envvar=settings.SETTINGS_PATH_VARIABLE,
    type=click.Path(exists=True, path_type=Path),
    help="The rendered settings file, as the master reads it.",
)
def check_agents(settings_path: Path) -> None:
    """List the agents that do not accept a live key of their policies.

    The list includes the receivers whose zone table does not have a live
    key of a machine. Exit with 1 if a machine did not answer or does not
    have a key.
    """
    built = settings.Settings.from_path(settings_path)
    failed = False
    with settings.installed(built):
        for finding in check(run_ssh):
            if finding.problem is None:
                click.echo(f"{finding.machine}: ok")
            else:
                failed = True
                click.echo(f"{finding.machine}: {finding.problem}")
    if failed:
        raise SystemExit(1)
