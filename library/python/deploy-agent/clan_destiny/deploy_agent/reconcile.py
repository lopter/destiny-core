# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Send the signatures of the build host to the copies of a receiver
that have none.

This runs on the build host, as the worker user, and not in the master:
the master sends the standard input of a command in one PB call, and
twisted refuses a string longer than 640 KiB.

The request has the signatures of the whole closure, and the receiver
compares them with its own store. Reading the store of the receiver from
here goes through its zone cache, where nix asks for each path in turn.

The integrity set of the policy file of this host decides which
signatures count. It is the same set on all machines, and it contains
the key of the upstream cache: the receiver substitutes the upstream
paths itself, and its copies of them have that signature only.
"""

import json
import subprocess
import sys
from collections.abc import Collection, Mapping

import pydantic

from . import config, protocol, signatures

#: The `ConnectTimeout` of ssh. The step on the master has a longer
#: deadline.
SSH_CONNECT_TIMEOUT_SEC = 10

#: The error of an agent whose forced command does not allow
#: `add-signatures` for the key.
_REFUSED_OPERATION = (
    f"{protocol.Operation.ADD_SIGNATURES} is not an operation this key "
    "may ask for"
)


class ReconcileError(Exception):
    """A read failed, ssh failed, or the agent refused the request."""


def reconcile(
    cfg: config.Config,
    *,
    machine: str,
    toplevel: str,
    receiver: str,
    identity: str,
    known_hosts: str,
    request_id: str,
) -> protocol.ReconcileSignaturesReport:
    """Add the signatures that the copies of the receiver do not have.

    Args:
        cfg: The policy of this host, for its integrity keys.
        machine: The machine of `toplevel`, in the zone of the receiver.
        receiver: The host name of the receiver for ssh.
        identity: The ssh key that the receiver accepts for
            `add-signatures`.
        known_hosts: The only `known_hosts` file that ssh reads.

    Returns:
        The report. `repair` is set when only a repair by hand can add the
        signatures.

    Raises:
        ReconcileError: A read failed, ssh failed, or the agent refused
            the request.
    """
    try:
        closure = signatures.read_closure(toplevel)
    except signatures.SignatureError as ex:
        raise ReconcileError(str(ex)) from ex
    entries = request_entries(
        closure,
        key_names=frozenset(
            signatures.public_keys(cfg.integrity_public_keys())
        ),
    )
    try:
        request = protocol.AddSignaturesRequest(
            machine=machine,
            toplevel=toplevel,
            signatures=entries,
            request_id=request_id,
        )
    except pydantic.ValidationError as ex:
        raise ReconcileError(
            f"the request for {toplevel} is not valid: {ex}"
        ) from ex
    line = request.to_line() + "\n"
    size = len(line.encode())
    if size > protocol.MAX_REQUEST_BYTES:
        return _report(
            machine=machine,
            entries=len(entries),
            request_bytes=size,
            repair=protocol.RepairReason.REQUEST_TOO_LONG,
        )
    proc = subprocess.run(
        ssh_command(receiver, identity=identity, known_hosts=known_hosts),
        input=line,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    # The agent writes its progress and its error on standard error.
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        if refused_operation(proc.stderr):
            return _report(
                machine=machine,
                entries=len(entries),
                request_bytes=size,
                repair=protocol.RepairReason.AGENT_REFUSED_OPERATION,
            )
        raise ReconcileError(
            f"the request to {receiver} failed with status "
            f"{proc.returncode}; the error of ssh or of the agent is above"
        )
    try:
        result = protocol.find_result(proc.stdout)
    except protocol.DecodeError as ex:
        raise ReconcileError(
            f"the agent on {receiver} did not confirm "
            f"{request.op}: {ex}"
        ) from ex
    if not isinstance(result, protocol.AddSignaturesResult):
        raise ReconcileError(
            f"the agent on {receiver} answered {result.op}, which does not "
            f"confirm {request.op}"
        )
    return _report(
        machine=machine,
        entries=len(entries),
        added=result.added,
        refused=result.refused,
        unsigned=result.unsigned,
        request_bytes=size,
    )


def request_entries(
    closure: Mapping[str, signatures.PathInfo], *, key_names: Collection[str]
) -> dict[str, tuple[str, ...]]:
    """Return the integrity signatures of each input-addressed path.

    Only the key names count here. The agent of the receiver checks each
    signature.
    """
    entries: dict[str, tuple[str, ...]] = {}
    for path in sorted(closure):
        info = closure[path]
        if info.content_addressed:
            continue
        sigs = tuple(
            sig
            for sig in info.signatures
            if signatures.key_name(sig) in key_names
        )
        if sigs:
            entries[path] = sigs
    return entries


def _report(
    *,
    machine: str,
    entries: int,
    added: int = 0,
    refused: tuple[protocol.Refusal, ...] = (),
    unsigned: tuple[str, ...] = (),
    request_bytes: int,
    repair: protocol.RepairReason | None = None,
) -> protocol.ReconcileSignaturesReport:
    return protocol.ReconcileSignaturesReport(
        machine=machine,
        entries=entries,
        added=added,
        refused=refused,
        unsigned=unsigned,
        request_bytes=request_bytes,
        repair=repair,
    )


def refused_operation(stderr: str) -> bool:
    """Return True if the agent refused `add-signatures` for the key.

    Only the last error line of the agent counts. ssh and the agent can
    write other lines.
    """
    lines = [
        line
        for line in stderr.splitlines()
        if line.startswith(protocol.SENTINEL)
    ]
    if not lines:
        return False
    try:
        payload = json.loads(lines[-1][len(protocol.SENTINEL) :])
    except json.JSONDecodeError:
        return False
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, str):
        return False
    return _REFUSED_OPERATION in error


def ssh_command(
    receiver: str, *, identity: str, known_hosts: str
) -> list[str]:
    """Make an ssh command line that does not use the ambient configuration.

    `-F none` makes ssh read no configuration file, where a `Host` block
    can change the host name, the port or the proxy. `IdentitiesOnly`
    makes ssh try only `identity`. `StrictHostKeyChecking` refuses a host
    key that is not in `known_hosts`, and `GlobalKnownHostsFile=/dev/null`
    makes `known_hosts` the only file that ssh reads host keys from.
    `BatchMode` makes a refused key fail the command, and not wait at a
    prompt.

    The master has the same options. This package does not depend on the
    master, thus the options are here too.
    """
    return [
        "ssh",
        "-F",
        "none",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        f"ConnectTimeout={SSH_CONNECT_TIMEOUT_SEC}",
        "-o",
        "Compression=yes",
        "-i",
        identity,
        f"root@{receiver}",
    ]
