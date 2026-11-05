# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Check the provenance of a system closure before the agent activates it.

An activation runs code from the closure, thus these checks are the
security boundary of the agent. They need no privilege and change
nothing.
"""

import json
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from . import config


class VerificationError(Exception):
    """The closure failed a check. The message names the check."""


def verify(cfg: config.Config, toplevel: str) -> frozenset[str]:
    """Do all the checks for this machine, with its accepted keys.

    Returns:
        The names of the accepted keys that signed the toplevel.

    Raises:
        VerificationError: A check failed.
    """
    return _verify_as(
        cfg, cfg.machine, toplevel, accepted_keys=cfg.accepted_keys
    )


def verify_for_machine(
    cfg: config.Config, machine: str, toplevel: str
) -> frozenset[str]:
    """Do all the checks for a zone machine, with the keys of that machine.

    A receiver does these checks before it adds a root for the closure.

    Returns:
        The names of the accepted keys that signed the toplevel.

    Raises:
        VerificationError: A check failed, or `machine` is not in the
            zone.
    """
    return _verify_as(
        cfg,
        machine,
        toplevel,
        accepted_keys=accepted_keys_for(cfg, machine),
    )


def accepted_keys_for(
    cfg: config.Config, machine: str
) -> tuple[config.AcceptedKey, ...]:
    """Return the accepted keys of a zone machine.

    Do not use the keys of all the zone machines. Otherwise, a receiver
    pins a closure that the owner of the machine did not sign.

    Raises:
        VerificationError: `machine` is not in the zone of this host.
    """
    keys = cfg.zone_machines.get(machine)
    if keys is None:
        raise VerificationError(
            f"{machine} is not a machine of this host's zone"
        )
    return keys


def _verify_as(
    cfg: config.Config,
    machine: str,
    toplevel: str,
    *,
    accepted_keys: Sequence[config.AcceptedKey],
) -> frozenset[str]:
    """Do all the checks for `machine`, and return the signer names.

    The cheap checks run first, thus a mistake gives a clear error.
    """
    check_name(machine, toplevel)
    check_input_addressed(toplevel)
    signers = check_policy_signature(accepted_keys, toplevel)
    # Open a file in the closure only after the signature check. A symlink
    # in an unsigned closure can make root read any file.
    check_hostname_file(machine, toplevel)
    check_closure_integrity(cfg, toplevel)
    return signers


def check_name(machine: str, toplevel: str) -> None:
    """Refuse a toplevel if its store path name is not for `machine`.

    The prefix for `quark` also matches `quark-2`. `check_hostname_file`
    refuses that case.

    Raises:
        VerificationError: The name does not start with the prefix.
    """
    _, _, after_hash = Path(toplevel).name.partition("-")
    prefix = expected_name_prefix(machine)
    if not after_hash.startswith(prefix):
        raise VerificationError(
            f"{toplevel} is not a system closure for {machine}: its store "
            f"path name does not start with {prefix!r}"
        )


def expected_name_prefix(machine: str) -> str:
    """Return the prefix of the store path name of a closure for `machine`."""
    return f"nixos-system-{machine}-"


def check_hostname_file(machine: str, toplevel: str) -> None:
    """Refuse a toplevel if its `etc/hostname` does not contain `machine`.

    Raises:
        VerificationError: The file is missing, or the name is different.
    """
    hostname_path = Path(toplevel) / "etc" / "hostname"
    if not hostname_path.is_file():
        raise VerificationError(
            f"{toplevel} has no etc/hostname, so it cannot be confirmed to "
            f"belong to {machine}"
        )
    found = hostname_path.read_text().strip()
    if found != machine:
        raise VerificationError(
            f"{toplevel} declares hostname {found!r} but was offered as a "
            f"closure for {machine!r}"
        )


def check_input_addressed(toplevel: str) -> None:
    """Refuse a content-addressed toplevel.

    `nix store verify` trusts a content-addressed path without a
    signature. Any local user can add such a path, with any name, with
    `nix-store --add`. See `CmdVerify::run` in nix `src/nix/verify.cc`.

    Raises:
        VerificationError: The toplevel is content addressed, or nix
            cannot read its path info.
    """
    if query(toplevel).content_addressed:
        raise VerificationError(
            f"{toplevel} is content addressed. Its name was chosen by "
            "whoever created it, and nix trusts such a path without a "
            "signature, so it cannot be a deployable system closure"
        )


def check_policy_signature(
    accepted_keys: Sequence[config.AcceptedKey], toplevel: str
) -> frozenset[str]:
    """Return the names of the accepted keys that signed the toplevel.

    The check runs `nix store verify` one time for each key, thus it knows
    which policy signed the closure. It reads no substituter.

    Do not compare the names in the `signatures` of the path info. nix
    stores a signature without verification, and any local user can add
    one to a path. See `LocalStore::addSignatures` in nix
    `src/libstore/local-store.cc`, and `AddSignatures` in `performOp` in
    nix `src/libstore/daemon.cc`.

    Raises:
        VerificationError: No accepted key signed the toplevel.
    """
    matched = frozenset(
        key.name
        for key in accepted_keys
        if _verify_paths(
            toplevel,
            keys=(key.nix_public_key,),
            recursive=False,
            substituters=(),
            contents=True,
        )
        is None
    )
    if not matched:
        present = ", ".join(query(toplevel).signature_names()) or "none"
        accepted = ", ".join(sorted(config.key_names(accepted_keys)))
        raise VerificationError(
            f"{toplevel} carries no signature that verifies against a "
            f"signing key accepted for this closure (accepted: "
            f"{accepted}; signature names present, unverified: {present})"
        )
    # During a key rotation, a closure can have two valid signatures.
    return matched


def check_closure_integrity(cfg: config.Config, toplevel: str) -> None:
    """Make sure that an integrity key signed each path of the closure.

    The integrity keys include `cache.nixos.org-1` and the keys of all the
    policies, thus this check cannot identify a policy. Do not use it in
    place of `check_policy_signature`.

    The check reads the substituters to find signatures that the local
    copy does not have. A cache cannot add trust this way. A signature
    covers only its path, and nix compares a content address with the
    path name.

    Raises:
        VerificationError: A path of the closure failed the check.
    """
    detail = _verify_paths(
        toplevel,
        keys=cfg.integrity_public_keys(),
        recursive=True,
        substituters=cfg.substituters,
        # Do not hash each path again. The signatures cover the hashes, and
        # the hash reads the full closure from the disk.
        contents=False,
    )
    if detail is not None:
        raise VerificationError(
            f"the closure of {toplevel} contains paths that do not verify "
            f"against any integrity key: {detail}"
        )


def _verify_paths(
    toplevel: str,
    *,
    keys: Sequence[str],
    recursive: bool,
    substituters: Sequence[str],
    contents: bool,
) -> str | None:
    """Run `nix store verify` on the toplevel with only `keys` trusted.

    Do not remove `--sigs-needed 1`. Without it, nix trusts a path that
    this machine built (an `ultimate` path) without a signature.

    Do not remove `--option secret-key-files ""`. nix also trusts the
    public part of each readable secret key, and it signs each local build
    with that key. Without this option, any local build passes the check.
    See `getDefaultPublicKeys` in nix `src/libstore/keys.cc`, and
    `Store::signPathInfo` in nix `src/libstore/store-api.cc`.

    For the signature lookup, this command reads caches only from
    `--substituter`. It ignores `--option substituters` there. See
    `CmdVerify` in nix `src/nix/verify.cc`.

    nix keeps a narinfo of a cache for 30 days, and a miss for one hour.
    The two cache options make nix ask the cache again, thus a signature
    that `add-signatures` added to the copy of the cache counts at once.

    Returns:
        None if the check passed, or else the error from nix.
    """
    argv = [
        "nix",
        "store",
        "verify",
        "--quiet",  # output failing paths only
        "--sigs-needed",
        "1",
        "--option",
        "trusted-public-keys",
        " ".join(keys),
        "--option",
        "secret-key-files",
        "",
        "--option",
        "narinfo-cache-positive-ttl",
        "0",
        "--option",
        "narinfo-cache-negative-ttl",
        "0",
    ]
    if recursive:
        argv.append("--recursive")
    if not contents:
        argv.append("--no-contents")
    # `nix store verify` realises its arguments. This option stops it from
    # fetching them, and the closure is already in the store.
    # `--substituter` is a different setting, thus the recursive check
    # still reads its caches.
    argv += ["--option", "substituters", ""]
    for uri in substituters:
        argv += ["--substituter", uri]
    argv.append(toplevel)
    proc = subprocess.run(
        argv, capture_output=True, encoding="utf-8", check=False
    )
    if proc.returncode == 0:
        return None
    # The status is a bitmask: 1 corrupt, 2 untrusted, 4 not valid. A usage
    # error also gives 1, thus each non-zero status is a refusal. See
    # `CmdVerify::run` in nix `src/nix/verify.cc`.
    return proc.stderr.strip() or f"nix store verify exited {proc.returncode}"


def query(toplevel: str) -> "PathInfo":
    """Read the path info of a path.

    Use the result only for `ca` and for error messages. It does not
    prove trust.

    Raises:
        VerificationError: nix cannot read the path info, or its output
            is not valid.
    """
    proc = subprocess.run(
        # Pin the format. Format 2 uses the base name as the key, thus
        # `payload.get(toplevel)` finds nothing.
        ["nix", "path-info", "--json-format", "1", "--json", toplevel],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise VerificationError(
            f"could not read path info for {toplevel}: {stderr}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise VerificationError(
            f"nix path-info did not return JSON for {toplevel}: {ex}"
        ) from ex
    if not isinstance(payload, dict):
        raise VerificationError(
            f"nix path-info returned an unexpected shape for {toplevel}"
        )
    entry = payload.get(toplevel)
    if not isinstance(entry, dict):
        raise VerificationError(
            f"nix path-info reported nothing for {toplevel}"
        )
    return PathInfo.from_json(toplevel, entry)


class PathInfo(NamedTuple):
    """The fields of `nix path-info` that this module reads."""

    path: str
    content_addressed: bool
    signatures: tuple[str, ...]

    @classmethod
    def from_json(cls, path: str, entry: dict[str, object]) -> "PathInfo":
        """Make a `PathInfo` from one entry of `nix path-info --json`.

        Raises:
            VerificationError: The signature list is not valid.
        """
        raw = entry.get("signatures") or ()
        if isinstance(raw, str) or not isinstance(raw, Iterable):
            raise VerificationError(
                f"nix path-info reported a malformed signature list for {path}"
            )
        return cls(
            path=path,
            content_addressed=entry.get("ca") is not None,
            signatures=tuple(str(s) for s in raw),
        )

    def signature_names(self) -> tuple[str, ...]:
        """Return the sorted signature names, for an error message only.

        Do not use them for a decision. nix stores a signature without
        verification, thus its name proves nothing.
        """
        names = []
        for signature in self.signatures:
            name, _, _ = signature.partition(":")
            if name:
                names.append(name)
        return tuple(sorted(names))
