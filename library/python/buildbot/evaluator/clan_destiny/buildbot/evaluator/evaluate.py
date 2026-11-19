# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Run nix-eval-jobs, and manage its garbage collection roots.

nix-eval-jobs does not go into `nixosConfigurations.<machine>`, thus a
`--select` expression gives the machines. It exits with 0 when an attribute
fails, and it has no timeout option, thus a watchdog stops it.
"""

import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import threading
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import NamedTuple, Protocol

import pydantic
from clan_destiny.buildbot.common import refs
from clan_destiny.buildbot.vars_gate import gate

from clan_destiny.buildbot.evaluator import models

from . import config

logger = logging.getLogger(__name__)

#: The size of the end of the log that a failure contains. The readers of
#: the build cannot open the log, thus they see only this excerpt.
STDERR_TAIL_BYTES = 1536

#: The attribute of each toplevel that holds the vars metadata.
VARS_ATTRIBUTE = "clanDestinyVars"

#: The attribute of each toplevel that holds the machine names of the
#: commit.
MACHINES_ATTRIBUTE = "clanDestinyMachines"

#: The first line of each run in a log. A log can contain more than one
#: run of a commit.
RUN_HEADER = "### clan-destiny-evaluator: "

#: The size of the random token in the error of an absent machine.
ABSENT_TOKEN_BYTES = 8


class EvaluationError(Exception):
    """nix-eval-jobs or nix failed, or wrote output that is not valid."""


class Absent(NamedTuple):
    """A requested machine that the commit does not have."""

    machine: str


def run(
    cfg: config.Config,
    ref: str,
    commit: str,
    machines: tuple[str, ...],
    log_path: Path,
) -> Generator[models.JobSuccess | models.JobError | Absent, None, None]:
    """Run nix-eval-jobs and yield each record when it arrives.

    A requested machine that the commit does not have gives an `Absent`,
    and not the error record of nix-eval-jobs.

    Close the generator to stop the process group. The function does not
    keep the records, because one record is approximately 90 KB.

    Standard error goes to `log_path`. NixOS module warnings go there, and
    not into the `warnings` field of a record.

    At the timeout, a watchdog kills the process group, not the process.
    `systemd-inhibit` stays as the parent of nix-eval-jobs. If
    nix-eval-jobs ignores SIGTERM, it keeps the pipe open and the read
    never ends.

    Raises:
        EvaluationError: nix-eval-jobs failed, did not finish in time, or
            wrote a line that is not a valid record.
    """
    gc_roots_dir(cfg, commit).mkdir(parents=True, exist_ok=True)
    yield from _run(cfg, ref, commit, machines, log_path)


class Terminable(Protocol):
    """The part of a subprocess that `_terminate` uses.

    A test can give a stand-in that does not implement all of `Popen`.
    """

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...


def kill_group(pid: int, number: int) -> None:
    """Send a signal to the process group of `pid`.

    Tests replace this function, and not `os.killpg`, which other code
    in the process also uses.
    """
    os.killpg(os.getpgid(pid), number)


def _terminate(proc: Terminable, grace_sec: int) -> None:
    """Stop the process group, and wait until it stops.

    The function sends SIGTERM, then SIGKILL after `grace_sec`. On SIGTERM,
    nix-eval-jobs stops its workers, and no `.drv` file stays half written.
    The signals go to the group, because `systemd-inhibit` stays as the
    parent of the command.
    """
    if proc.poll() is not None:
        return
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            kill_group(proc.pid, number)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(timeout=grace_sec)
            return
        except subprocess.TimeoutExpired:
            continue
    logger.error(
        "the evaluation process group survived SIGKILL; it is reparented "
        "to init and holds this run's pipe open"
    )


def gc_roots_dir(cfg: config.Config, commit: str) -> Path:
    """Return the directory of the garbage collection roots of a commit.

    The roots stay until the record of the commit goes, because a pipeline
    can build hours after the evaluation. Two runs of one commit share the
    directory.
    """
    return cfg.gc_roots_dir / commit


def prune_gc_roots(cfg: config.Config, keep: set[str]) -> None:
    """Remove the roots of each commit that is not in `keep`.

    Args:
        cfg: The evaluator configuration.
        keep: The commits in the record store.
    """
    if not cfg.gc_roots_dir.is_dir():
        return
    for roots in cfg.gc_roots_dir.iterdir():
        if roots.name not in keep:
            drop_gc_roots(roots)


def drop_gc_roots(roots: Path) -> None:
    """Remove the roots of one commit. Log an error, but do not raise it.

    A failure here must not fail an evaluation that succeeded. The next
    run tries again.
    """
    try:
        shutil.rmtree(roots)
    except FileNotFoundError:
        pass
    except OSError as ex:
        logger.warning(
            "could not remove the evaluation roots at %s: %s", roots, ex
        )


def _run(
    cfg: config.Config,
    ref: str,
    commit: str,
    machines: tuple[str, ...],
    log_path: Path,
) -> Iterator[models.JobSuccess | models.JobError | Absent]:
    """Run the subprocess for `run`."""
    absent_token = secrets.token_hex(ABSENT_TOKEN_BYTES)
    returncode: int | None = None
    killed = threading.Event()
    with (
        log_path.open("ab") as stderr,
        subprocess.Popen(
            argv(cfg, ref, commit, machines, absent_token),
            stdout=subprocess.PIPE,
            stderr=stderr,
            # The new session gives the command its own process group.
            start_new_session=True,
        ) as proc,
    ):
        assert proc.stdout is not None

        def _expire() -> None:
            # The flag records the timeout. The state of the timer is not
            # reliable if the run ends at the same time.
            killed.set()
            _terminate(proc, cfg.grace_sec)

        watchdog = threading.Timer(cfg.evaluate_timeout_sec, _expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    record = models.parse_record(json.loads(line))
                except json.JSONDecodeError as ex:
                    _terminate(proc, cfg.grace_sec)
                    raise EvaluationError(
                        f"nix-eval-jobs wrote a line that is not JSON: {ex}"
                    ) from ex
                except pydantic.ValidationError as ex:
                    _terminate(proc, cfg.grace_sec)
                    raise EvaluationError(
                        f"nix-eval-jobs wrote a record this evaluator "
                        f"cannot read: {ex}"
                    ) from ex
                yield _absent_or_record(record, absent_token)
            returncode = proc.wait(timeout=cfg.grace_sec)
        finally:
            # Stop the group before you cancel the watchdog, and do both
            # before `Popen.__exit__`. `__exit__` waits for the child
            # without a timeout, for example when a caller closes the
            # generator.
            _terminate(proc, cfg.grace_sec)
            watchdog.cancel()
    if returncode is not None and returncode != 0:
        if killed.is_set():
            raise EvaluationError(
                f"the evaluation of {commit} was killed after "
                f"{cfg.evaluate_timeout_sec} seconds; it last wrote:\n"
                + stderr_tail(log_path)
            )
        raise EvaluationError(
            f"nix-eval-jobs exited {returncode}:\n" + stderr_tail(log_path)
        )


def _absent_or_record(
    record: models.JobSuccess | models.JobError, absent_token: str
) -> models.JobSuccess | models.JobError | Absent:
    """Return an `Absent` for the error that `mkJob` throws, else the record.

    The comparison is on the last line, which is the message of the
    `throw`. The trace before it quotes the source of the `throw`, also
    for an error on the next line.
    """
    if not isinstance(record, models.JobError) or record.fatal:
        return record
    last_line = record.error.rstrip().rpartition("\n")[2].strip()
    if last_line != f"error: {absent_message(absent_token, record.attr)}":
        return record
    return Absent(machine=record.attr)


def absent_message(absent_token: str, machine: str) -> str:
    """Return the message that `mkJob` throws for an absent machine.

    The token is random for each run. Thus a module of the evaluated
    commit cannot throw the same message to hide its own error.
    """
    return (
        f"clan-destiny-evaluator {absent_token}: {machine} is not in"
        " nixosConfigurations"
    )


def stderr_tail(log_path: Path, budget: int = STDERR_TAIL_BYTES) -> str:
    """Return the last full lines of the log, in at most `budget` bytes.

    The excerpt starts after the last `RUN_HEADER`, thus it does not quote
    an earlier run.
    """
    try:
        with log_path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - budget))
            raw = handle.read()
    except OSError as ex:
        return f"(the evaluation log at {log_path} cannot be read: {ex})"
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if size > budget and lines:
        lines = lines[1:]
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(RUN_HEADER):
            lines = lines[index + 1 :]
            break
    text = "\n".join(lines).strip()
    return text or "(nothing on standard error)"


def argv(
    cfg: config.Config,
    ref: str,
    commit: str,
    machines: tuple[str, ...],
    absent_token: str,
) -> list[str]:
    flake = refs.flake_url(
        repository=cfg.repository,
        ref=ref,
        commit=commit,
        attr=cfg.flake_attr,
    )
    command = [
        "nix-eval-jobs",
        "--flake",
        flake,
        "--select",
        select_expression(machines, absent_token),
        "--apply",
        APPLY_EXPRESSION,
        "--workers",
        str(cfg.workers),
        "--max-memory-size",
        str(cfg.max_memory_size_mib),
        "--gc-roots-dir",
        str(gc_roots_dir(cfg, commit)),
        "--check-cache-status",
    ]
    if not cfg.inhibit_sleep:
        return command
    # `master/steps/utils.py` builds the same prefix. Do not import it:
    # the evaluator does not depend on the master.
    return [
        "systemd-inhibit",
        "--what=sleep",
        "--who=clan-destiny-evaluator",
        f"--why=evaluating {commit[:12]}",
        *command,
    ]


#: Return the vars metadata of each job and the machine names of the
#: commit as the `extraValue` of the job. `models.JobSuccess` reads it.
APPLY_EXPRESSION = (
    f"d: {{ vars = d.{VARS_ATTRIBUTE}; machines = d.{MACHINES_ATTRIBUTE}; }}"
)


def select_expression(machines: tuple[str, ...], absent_token: str) -> str:
    """Return the `--select` expression for these machines.

    The expression adds the vars metadata of each machine to its toplevel,
    and the names of all the machines of the commit. `//` keeps `type`,
    `drvPath` and the outputs, thus the derivation and its path do not
    change.

    A machine that `nixosConfigurations` does not have throws
    `absent_message`.

    Nix quotes the line of an error and the lines before and after it.
    Thus the long body of `getVarsMetadata` is on its own line, away from
    `mkJob`, and each machine name is on its own line.

    The machine names go into a Nix expression without escapes. Only
    `protocol.MachineName` makes this safe: it allows only
    `[a-z][a-z0-9-]*`. Apply the same rule to each other caller.
    """
    lines = (
        "c: let",
        "  mkJob = machine:",
        "    if !(c ? ${machine}) then throwAbsent machine else",
        "    let cfg = c.${machine}.config;",
        "    in cfg.system.build.toplevel // {",
        f"      {VARS_ATTRIBUTE} = getVarsMetadata cfg;",
        f"      {MACHINES_ATTRIBUTE} = builtins.attrNames c;",
        "    };",
        "  machines = [",
        *(f'    "{machine}"' for machine in machines),
        "  ];",
        "  throwAbsent = machine:",
        f'    throw "{absent_message(absent_token, "${machine}")}";',
        "  getVarsMetadata = cfg:",
        f"    {gate.guarded_metadata('cfg')};",
        "in builtins.listToAttrs (",
        "  map (name: { inherit name; value = mkJob name; }) machines",
        ")",
    )
    return "\n".join(lines)


def source_path(cfg: config.Config, ref: str, commit: str) -> str:
    """Return the store path of the flake source of a commit.

    The vars gate reads this tree, and not a working copy that can change.

    Raises:
        EvaluationError: nix failed, did not finish in time, or gave no
            source path.
    """
    flake = refs.flake_url(repository=cfg.repository, ref=ref, commit=commit)
    try:
        proc = subprocess.run(
            [
                "nix",
                "flake",
                "metadata",
                "--json",
                # nix-eval-jobs uses the same lock options, thus the two
                # commands resolve the same inputs.
                "--no-update-lock-file",
                "--no-use-registries",
                flake,
            ],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=cfg.source_timeout_sec,
        )
    except subprocess.TimeoutExpired as ex:
        raise EvaluationError(
            f"nix flake metadata for {commit} did not finish within "
            f"{cfg.source_timeout_sec} seconds"
        ) from ex
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise EvaluationError(
            f"could not resolve the source of {commit}: {stderr}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise EvaluationError(
            f"nix flake metadata did not return JSON for {commit}: {ex}"
        ) from ex
    path = payload.get("path") if isinstance(payload, dict) else None
    if not isinstance(path, str):
        raise EvaluationError(
            f"nix flake metadata reported no source path for {commit}"
        )
    return path
