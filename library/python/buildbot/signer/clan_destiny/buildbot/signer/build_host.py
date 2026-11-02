# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Read the evaluator record of a commit from the build host.

The signer reads the record over ssh, with its own key. The caller never
supplies the record, because the signer does not trust the orchestrator.
"""

import dataclasses
import os
import selectors
import subprocess
import time
from collections.abc import Sequence

from clan_destiny.buildbot.common import records

from clan_destiny.buildbot.signer import store

from . import config

#: The maximum size of the stderr tail that an error quotes. The tail
#: contains the reason from ssh or from the forced command.
MAX_STDERR_BYTES = 8 * 1024

_READ_SIZE = 64 * 1024


class Error(Exception):
    """The signer cannot read the record. This is not a missing record."""


class OutputTooLarge(Exception):
    """The command wrote more bytes than the limit."""


@dataclasses.dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: bytes
    stderr: bytes


def run_bounded(
    argv: Sequence[str],
    *,
    timeout_sec: float,
    max_stdout: int,
    max_stderr: int = MAX_STDERR_BYTES,
) -> Completed:
    """Run a command, and keep at most `max_stdout` bytes of its stdout.

    `subprocess.run` keeps all the output, and the signer does not trust
    the build host with its memory. This function keeps only the tail of
    stderr. It kills the command before it raises.

    Raises:
        subprocess.TimeoutExpired: The command did not finish in time.
        OutputTooLarge: The stdout is larger than `max_stdout`.
    """
    deadline = time.monotonic() + timeout_sec
    stdout = bytearray()
    stderr = bytearray()
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ, stdout)
                selector.register(proc.stderr, selectors.EVENT_READ, stderr)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout_sec)
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fd, _READ_SIZE)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        buffer: bytearray = key.data
                        buffer += chunk
                        if buffer is stdout and len(stdout) > max_stdout:
                            raise OutputTooLarge(
                                f"more than {max_stdout} bytes on standard "
                                "output"
                            )
                        if buffer is stderr and len(stderr) > max_stderr:
                            del stderr[: len(stderr) - max_stderr]
            remaining = max(0.0, deadline - time.monotonic())
            returncode = proc.wait(timeout=remaining)
        except BaseException:
            proc.kill()
            raise
    return Completed(
        returncode=returncode, stdout=bytes(stdout), stderr=bytes(stderr)
    )


def read_record(
    build_host: config.BuildHost, commit: str, *, timeout_sec: float
) -> records.Evaluation | None:
    """Return the record of `commit`, or None if the evaluator has none.

    A missing record usually means that the reference moved. Thus a
    transport failure must not look like a missing record.

    Raises:
        Error: The signer cannot read the record.
    """
    try:
        proc = run_bounded(
            build_host.ssh_command(store.READ_RECORD, commit),
            timeout_sec=timeout_sec,
            max_stdout=store.MAX_RECORD_BYTES,
        )
    except subprocess.TimeoutExpired as ex:
        raise Error(
            f"reading the record of {commit} from {build_host.host} did "
            f"not finish within {timeout_sec} seconds"
        ) from ex
    except OutputTooLarge as ex:
        raise Error(
            f"the record of {commit} from {build_host.host} is larger "
            f"than {store.MAX_RECORD_BYTES} bytes"
        ) from ex
    except OSError as ex:
        raise Error(
            f"could not start ssh to read the record of {commit} from "
            f"{build_host.host}: {ex}"
        ) from ex
    if proc.returncode == store.EXIT_NO_RECORD:
        return None
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise Error(
            f"could not read the record of {commit} from "
            f"{build_host.host}: "
            f"{stderr or f'ssh exited {proc.returncode}'}"
        )
    try:
        evaluation = records.Evaluation.model_validate_json(proc.stdout)
    except ValueError as ex:
        raise Error(
            f"the record of {commit} from {build_host.host} is not "
            f"readable: {ex}"
        ) from ex
    if evaluation.commit != commit:
        # The build host finds the record by its commit, thus a different
        # commit is a fault.
        raise Error(
            f"asked {build_host.host} for the record of {commit} and "
            f"was given the record of {evaluation.commit}"
        )
    return evaluation
