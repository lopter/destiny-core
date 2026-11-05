# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Read one request from standard input and do the operation.

The agent does not trust the caller. The machine name, the keys and the
zone machines come from the policy file, and never from the request.
"""

import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from . import activate, config, gcroots, protocol, provenance, signatures


def handle(cfg: config.Config, allowed: frozenset[protocol.Operation]) -> None:
    """Read one request, do the operation, and write the reply.

    Args:
        cfg: The policy of the machine.
        allowed: The operations that the forced command of the SSH key
            allows.

    Raises:
        SystemExit: The operation failed. The error is on standard error.
    """
    request = _read_request()
    if request.op not in allowed:
        # The builder key must not get `deploy`. Check the set again, in
        # case the forced command of a key is wrong.
        _fail(
            f"{request.op} is not an operation this key may ask for "
            f"(allowed: {', '.join(sorted(allowed)) or 'none'})"
        )
    match request:
        case protocol.PingRequest():
            _emit(
                protocol.PingResult(
                    machine=cfg.machine,
                    accepted_keys=_names(cfg.accepted_keys),
                    zone_accepted_keys=(
                        {
                            machine: _names(keys)
                            for machine, keys in cfg.zone_machines.items()
                        }
                        if cfg.zone_machines
                        else None
                    ),
                )
            )
        case protocol.DeployRequest():
            _deploy(cfg, request)
        case protocol.RegisterRootRequest():
            _register_root(cfg, request)
        case protocol.AddSignaturesRequest():
            _add_signatures(cfg, request)
        case _:
            # A new operation fails here until it has a case.
            _fail(
                f"{type(request).__name__} is not an operation this agent "
                "implements"
            )


def _read_request() -> protocol.Request:
    line = sys.stdin.buffer.readline(protocol.MAX_REQUEST_BYTES + 1)
    if not line.strip():
        _fail("no request on standard input")
    try:
        return protocol.decode_request(line)
    except protocol.DecodeError as ex:
        _fail(f"could not decode request: {ex}")


def _emit(result: protocol.Result) -> None:
    sys.stdout.write(result.to_line() + "\n")
    sys.stdout.flush()


def _deploy(cfg: config.Config, request: protocol.DeployRequest) -> None:
    sys.stderr.write(
        f"clan-destiny-deploy[{request.request_id}]: "
        f"{request.action} {request.toplevel}\n"
    )
    # Check the name before the realise. Otherwise, a caller can make
    # this machine fetch any path that a trusted key signed.
    try:
        provenance.check_name(cfg.machine, request.toplevel)
    except provenance.VerificationError as ex:
        _fail(f"Authorization failed: {ex}")
    # Lock the realise and the check too, not only the activation.
    # Otherwise, a slow deployment can activate an older closure after a
    # fast one activated a newer closure.
    try:
        with activate.locked(cfg):
            try:
                activate.realise(cfg, request.toplevel)
            except activate.ActivationError as ex:
                _fail(str(ex))
            try:
                # This runs `check_name` again, which has no side effect.
                signers = provenance.verify(cfg, request.toplevel)
            except provenance.VerificationError as ex:
                _fail(f"Authorization failed: {ex}")
            generation, label = activate.activate(
                cfg, request.toplevel, request.action
            )
    except activate.LockError as ex:
        _fail(str(ex))
    except activate.ActivationError as ex:
        _fail(str(ex))
    _emit(
        protocol.DeployResult(
            machine=cfg.machine,
            generation=generation,
            label=label,
            signer=",".join(sorted(signers)),
            signer_policy=_policy_of(cfg.accepted_keys, signers),
            action=request.action,
        )
    )


def _register_root(
    cfg: config.Config, request: protocol.RegisterRootRequest
) -> None:
    try:
        # The reply names the policy from the keys of the zone machine,
        # not from the keys of this host.
        accepted_keys = provenance.accepted_keys_for(cfg, request.machine)
        signers = provenance.verify_for_machine(
            cfg, request.machine, request.toplevel
        )
    except provenance.VerificationError as ex:
        _fail(f"Authorization failed: {ex}")
    try:
        generation = gcroots.register(cfg, request.machine, request.toplevel)
    except gcroots.GcRootError as ex:
        _fail(str(ex))
    _emit(
        protocol.RegisterRootResult(
            machine=request.machine,
            root=generation,
            signer=",".join(sorted(signers)),
            signer_policy=_policy_of(accepted_keys, signers),
        )
    )


def _add_signatures(
    cfg: config.Config, request: protocol.AddSignaturesRequest
) -> None:
    sys.stderr.write(
        f"clan-destiny-deploy[{request.request_id}]: add-signatures "
        f"{request.toplevel}, {len(request.signatures)} paths\n"
    )
    try:
        # The key set is not used: the verb checks no policy signature.
        # The lookup refuses a machine outside the zone.
        provenance.accepted_keys_for(cfg, request.machine)
        # Only the name. `etc/hostname` is a file of the closure, and no
        # signature of the closure was checked yet.
        provenance.check_name(request.machine, request.toplevel)
    except provenance.VerificationError as ex:
        _fail(f"Authorization failed: {ex}")
    try:
        closure = signatures.read_closure(request.toplevel)
    except signatures.SignatureError as ex:
        _fail(str(ex))
    if closure[request.toplevel].content_addressed:
        _fail(
            f"Authorization failed: {request.toplevel} is content "
            "addressed, so it cannot be a system closure"
        )
    checked = signatures.check_entries(
        closure,
        request.signatures,
        keys=signatures.public_keys(cfg.integrity_public_keys()),
    )
    try:
        added = signatures.add(closure, checked.accepted)
    except signatures.SignatureError as ex:
        _fail(str(ex))
    _emit(
        protocol.AddSignaturesResult(
            machine=request.machine,
            added=added,
            refused=checked.refused,
            unsigned=checked.unsigned,
        )
    )


def _names(keys: Sequence[config.AcceptedKey]) -> tuple[str, ...]:
    return tuple(sorted(config.key_names(keys)))


def _policy_of(
    accepted_keys: Sequence[config.AcceptedKey], signers: frozenset[str]
) -> str:
    """Return the signing policies of the signers, joined with commas."""
    return ",".join(sorted(config.policies_for_keys(accepted_keys, signers)))


def _fail(message: str) -> NoReturn:
    # Write the error on standard error, thus a caller cannot read it as
    # a result. A caller that merges the streams still finds the line.
    sys.stderr.write(
        protocol.SENTINEL
        + json.dumps({"error": message}, separators=(",", ":"))
        + "\n"
    )
    raise SystemExit(1)
