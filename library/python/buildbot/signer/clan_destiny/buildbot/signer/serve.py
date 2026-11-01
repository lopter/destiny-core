# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The forced command that signs a toplevel, and its checks.

sshd runs `handle` one time for each session. The checks are: the
reference selects one policy, the policy allows the machine, and the
build host has a record of the resolved commit with the same toplevel.
"""

import logging
import logging.handlers
from pathlib import Path
from typing import BinaryIO

from clan_destiny.buildbot.common import refs, wire
from clan_destiny.buildbot.common.protocol import signer as protocol

from . import build_host, config, sign

logger = logging.getLogger(__name__)

#: The syslog socket of the journal.
_SYSLOG_SOCKET = Path("/dev/log")


def setup_logging(stderr: logging.Handler) -> None:
    """Log to the session and to the journal of this host.

    The journal keeps a log that the caller cannot change. The function
    does not log to the journal if the syslog socket does not exist.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    stderr.setFormatter(logging.Formatter("clan-destiny-signer: %(message)s"))
    root.addHandler(stderr)
    if _SYSLOG_SOCKET.is_socket():
        journal = logging.handlers.SysLogHandler(address=str(_SYSLOG_SOCKET))
        journal.setFormatter(
            logging.Formatter("clan-destiny-signer: %(message)s")
        )
        root.addHandler(journal)


def handle(cfg: config.Config, stdin: BinaryIO, stdout: BinaryIO) -> int:
    """Read one request, and write one answer line.

    Returns:
        The exit status of the session.
    """
    try:
        request = _read_request(stdin)
    except _Refused as ex:
        return _refuse(stdout, str(ex))
    logger.info(
        "asked to sign %s for %s at %s",
        request.toplevel,
        request.machine,
        request.ref,
    )
    try:
        done = _sign(cfg, request)
    except _Refused as ex:
        return _refuse(stdout, str(ex))
    except Exception as ex:
        logger.exception("request failed")
        return _refuse(stdout, str(ex))
    logger.info(
        "signed %s for %s at %s (%s) with %s",
        done.toplevel,
        request.machine,
        request.ref,
        done.commit,
        ", ".join(done.key_names),
    )
    stdout.write(done.to_line())
    stdout.flush()
    return protocol.EXIT_SIGNED


class _Refused(Exception):
    """A refusal, worded for the caller."""


def _read_request(stdin: BinaryIO) -> protocol.SignRequest:
    # Read one byte more than the limit, to find a request that is too
    # long. A request at the limit is accepted with its newline.
    line = stdin.readline(wire.MAX_REQUEST_BYTES + 1)
    if len(line.removesuffix(b"\n")) > wire.MAX_REQUEST_BYTES:
        msg = f"the request is longer than {wire.MAX_REQUEST_BYTES} bytes"
        raise _Refused(msg)
    if not line.strip():
        raise _Refused("no request on standard input")
    try:
        return protocol.decode_request(line)
    except wire.DecodeError as ex:
        raise _Refused(f"could not decode request: {ex}") from ex


def _refuse(stdout: BinaryIO, message: str) -> int:
    logger.warning("refused: %s", message)
    failure = protocol.Failure(error=wire.clamp_error(message)).to_line()
    stdout.write(failure)
    stdout.flush()
    return protocol.EXIT_REFUSED


def _sign(
    cfg: config.Config, request: protocol.SignRequest
) -> protocol.SignDone:
    try:
        policy = cfg.select(request.ref)
    except config.Error as ex:
        raise _Refused(str(ex)) from ex
    if request.machine not in policy.machines:
        raise _Refused(
            f"the signing policy {policy.policy_name!r} may not sign "
            f"for {request.machine}"
        )

    # The signer resolves the reference itself, because the caller is not
    # trusted. If the reference moved since the evaluation, the signer refuses.
    commit = refs.resolve(
        repository=cfg.repository,
        ref=request.ref,
        timeout_sec=cfg.ls_remote_timeout_sec,
    )
    evaluation = build_host.read_record(
        cfg.build_host, commit, timeout_sec=cfg.record_timeout_sec
    )
    if evaluation is None:
        raise _Refused(
            f"{request.ref} points at {commit}, and no evaluation of "
            "that commit is on record; the reference moved after the "
            "build started, or the evaluation has not reached this "
            "machine yet"
        )

    expected = evaluation.toplevel_for(request.machine)
    if expected is None:
        # The evaluator writes the record one machine at a time. Thus the
        # machine failed, or its evaluation is not complete.
        raise _Refused(
            f"the record of {commit} has no toplevel for "
            f"{request.machine}: that machine did not evaluate at this "
            "commit, or its evaluation has not finished yet"
        )
    if expected != request.toplevel:
        # The caller supplies the path. This check stops a signature on a
        # path that the evaluation did not produce.
        raise _Refused(
            f"{request.toplevel} is not the toplevel {commit} evaluates "
            f"to for {request.machine}"
        )

    sign.sign(cfg=cfg, policy=policy, toplevel=request.toplevel)
    return protocol.SignDone(
        commit=commit,
        toplevel=request.toplevel,
        key_names=policy.key_names,
    )
