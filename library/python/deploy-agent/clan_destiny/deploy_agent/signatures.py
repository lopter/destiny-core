# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Add signatures to the copies of the paths of a closure.

`nix copy` does not transfer a path that the receiver already has, thus
the copy of the receiver keeps its own signatures, possibly none. The
agent adds the signatures of the build host, but only those that verify
with an integrity key over the copy of this store.

`nix store copy-sigs` adds the signatures of another store without a
check, and nix has no command that adds a signature given as a string.
Thus the agent checks each signature itself, writes the accepted ones to
a temporary binary cache, and `copy-sigs` reads them from there.
"""

import base64
import binascii
import json
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Self

import cryptography.exceptions
from cryptography.hazmat.primitives.asymmetric import ed25519

from . import protocol

STORE_DIR = "/nix/store"

#: The alphabet of the base-32 encoding of nix, without e, o, u and t.
_NIX32_ALPHABET = "0123456789abcdfghijklmnpqrsvwxyz"

_ED25519_PUBLIC_KEY_BYTES = 32
_ED25519_SIGNATURE_BYTES = 64


class SignatureError(Exception):
    """nix failed, or its output is not valid."""


def read_closure(toplevel: str) -> dict[str, "PathInfo"]:
    """Read the path info of each path of the closure of `toplevel`, in
    the local store.

    Not through a binary cache: nix then asks for each path in turn, and
    a closure takes minutes across zones.

    Raises:
        SignatureError: nix failed, or its output is not valid.
    """
    proc = subprocess.run(
        [
            "nix",
            "path-info",
            "--json-format",
            "1",
            "--json",
            "--recursive",
            toplevel,
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise SignatureError(
            f"could not read the closure of {toplevel}: {stderr}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise SignatureError(
            f"nix path-info did not return JSON for {toplevel}: {ex}"
        ) from ex
    if not isinstance(payload, dict):
        raise SignatureError(
            f"nix path-info returned an unexpected shape for {toplevel}"
        )
    closure = {
        path: PathInfo.from_json(path, entry)
        for path, entry in payload.items()
    }
    if toplevel not in closure:
        raise SignatureError(f"nix path-info reported nothing for {toplevel}")
    return closure


class PathInfo(NamedTuple):
    """The fields of `nix path-info --json-format 1` that sign a path."""

    path: str
    #: The SRI form that `nix path-info --json` gives, `sha256-<base64>`.
    nar_hash: str
    nar_size: int
    #: The full store paths, sorted.
    references: tuple[str, ...]
    signatures: tuple[str, ...]
    content_addressed: bool

    @classmethod
    def from_json(cls, path: str, entry: object) -> Self:
        """Make a `PathInfo` from one entry of `nix path-info --json`.

        Raises:
            SignatureError: A field is missing or not valid.
        """
        if not isinstance(entry, dict):
            raise SignatureError(
                f"nix path-info reported no path info for {path}; the path "
                "is not valid in that store"
            )
        nar_hash = entry.get("narHash")
        nar_size = entry.get("narSize")
        references = entry.get("references")
        signatures = entry.get("signatures") or []
        if not (
            isinstance(nar_hash, str)
            and isinstance(nar_size, int)
            and isinstance(references, list)
            and all(isinstance(ref, str) for ref in references)
            and isinstance(signatures, list)
            and all(isinstance(sig, str) for sig in signatures)
        ):
            raise SignatureError(
                f"nix path-info reported a malformed path info for {path}"
            )
        return cls(
            path=path,
            nar_hash=nar_hash,
            nar_size=nar_size,
            references=tuple(sorted(references)),
            signatures=tuple(signatures),
            content_addressed=entry.get("ca") is not None,
        )

    def fingerprint(self) -> str:
        """Return the bytes that a nix signature of this copy signs.

        See `ValidPathInfo::fingerprint` in nix
        `src/libstore/path-info.cc`.

        Raises:
            SignatureError: The NAR hash is not a SHA-256 SRI hash.
        """
        return ";".join(
            (
                "1",
                self.path,
                nar_hash_nix32(self.nar_hash),
                str(self.nar_size),
                ",".join(self.references),
            )
        )

    def signature_names(self) -> frozenset[str]:
        """Return the key names of the signatures.

        A name proves nothing. Use it only to decide what to ask for.
        """
        return frozenset(key_name(sig) for sig in self.signatures)


def nar_hash_nix32(sri: str) -> str:
    """Convert `sha256-<base64>` to `sha256:<nix32>`.

    Raises:
        SignatureError: `sri` is not a SHA-256 SRI hash.
    """
    algorithm, _, encoded = sri.partition("-")
    try:
        digest = base64.b64decode(encoded, validate=True)
    except binascii.Error as ex:
        raise SignatureError(f"{sri!r} is not an SRI hash: {ex}") from ex
    if algorithm != "sha256" or len(digest) != 32:
        raise SignatureError(f"{sri!r} is not a SHA-256 SRI hash")
    return f"sha256:{nix32(digest)}"


def nix32(data: bytes) -> str:
    """Encode `data` in the base-32 encoding of nix.

    nix writes the last 5-bit group first. See `BaseNix32::encode` in nix
    `src/libutil/base-nix-32.cc`.
    """
    length = (len(data) * 8 - 1) // 5 + 1
    chars = []
    for n in range(length - 1, -1, -1):
        bit = n * 5
        index, shift = divmod(bit, 8)
        value = data[index] >> shift
        if index + 1 < len(data):
            value |= data[index + 1] << (8 - shift)
        chars.append(_NIX32_ALPHABET[value & 0x1F])
    return "".join(chars)


def key_name(signature: str) -> str:
    """Return the key name of a `<key name>:<base64>` signature."""
    name, _, _ = signature.partition(":")
    return name


def public_keys(integrity_keys: Iterable[str]) -> dict[str, str]:
    """Return the base64 body of each `<name>:<base64>` key, by name."""
    keys = {}
    for key in integrity_keys:
        name, _, body = key.partition(":")
        keys[name] = body
    return keys


def check(
    info: PathInfo, signature: str, keys: Mapping[str, str]
) -> str | None:
    """Check one signature over the copy of this store.

    Args:
        info: The path info of the copy of this store.
        keys: The integrity keys, by name. See `public_keys`.

    Returns:
        None if the signature verifies, or else the reason of the refusal.
    """
    name, _, encoded = signature.partition(":")
    body = keys.get(name)
    if body is None:
        return f"{name} is not a key of the integrity set"
    try:
        key = base64.b64decode(body, validate=True)
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error:
        return "the signature or its key is not valid base64"
    if len(key) != _ED25519_PUBLIC_KEY_BYTES:
        return f"the integrity key {name} is not an Ed25519 public key"
    if len(raw) != _ED25519_SIGNATURE_BYTES:
        return "the signature is not an Ed25519 signature"
    try:
        fingerprint = info.fingerprint()
    except SignatureError as ex:
        return str(ex)
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(key).verify(
            raw, fingerprint.encode()
        )
    except cryptography.exceptions.InvalidSignature:
        return (
            "the signature does not verify over this store's copy of the "
            "path: its NAR hash, NAR size or references differ"
        )
    return None


class Checked(NamedTuple):
    """The entries of a request, checked against the closure of this store."""

    #: The signatures that verify, by path.
    accepted: dict[str, tuple[str, ...]]
    refused: tuple[protocol.Refusal, ...]
    #: The input-addressed paths that need a signature, and that the
    #: request has no entry for.
    unsigned: tuple[str, ...]


def check_entries(
    closure: Mapping[str, PathInfo],
    entries: Mapping[str, Sequence[str]],
    keys: Mapping[str, str],
) -> Checked:
    """Check the signatures of a request against the closure of this store.

    The request has an entry for each signed path of the closure on the
    build host. Only the entries of the input-addressed copies without an
    integrity signature that verifies are checked, the others are
    ignored.

    Args:
        closure: The closure of the toplevel of the request, in this store.
        entries: The signatures of the request, by path.
        keys: The integrity keys, by name. See `public_keys`.
    """
    needed = frozenset(
        path
        for path, info in closure.items()
        if not info.content_addressed
        and all(check(info, sig, keys) is not None for sig in info.signatures)
    )
    accepted: dict[str, tuple[str, ...]] = {}
    refused: list[protocol.Refusal] = []
    for path, sigs in entries.items():
        if path in closure and path not in needed:
            continue
        for sig in sigs:
            if path not in closure:
                reason: str | None = "the path is not in the closure"
            else:
                reason = check(closure[path], sig, keys)
            if reason is None:
                accepted[path] = (*accepted.get(path, ()), sig)
            else:
                refused.append(
                    protocol.Refusal(
                        path=path, key_name=key_name(sig), reason=reason
                    )
                )
    return Checked(
        accepted=accepted,
        refused=tuple(refused),
        unsigned=tuple(sorted(needed - entries.keys())),
    )


def add(
    closure: Mapping[str, PathInfo], accepted: Mapping[str, Sequence[str]]
) -> int:
    """Add the accepted signatures to the copies of this store.

    Returns:
        The number of signatures that the copies did not have.

    Raises:
        SignatureError: `nix store copy-sigs` failed.
    """
    added = sum(
        len(set(sigs) - set(closure[path].signatures))
        for path, sigs in accepted.items()
    )
    if added == 0:
        return 0
    with tempfile.TemporaryDirectory(prefix="clan-destiny-sigs-") as tmp:
        directory = Path(tmp)
        write_cache(directory, closure, accepted)
        proc = subprocess.run(
            [
                "nix",
                "store",
                "copy-sigs",
                "--substituter",
                f"file://{directory}",
                "--stdin",
            ],
            input="".join(f"{path}\n" for path in accepted),
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise SignatureError(
            f"nix store copy-sigs could not add the signatures: {stderr}"
        )
    return added


def write_cache(
    directory: Path,
    closure: Mapping[str, PathInfo],
    accepted: Mapping[str, Sequence[str]],
) -> None:
    """Write a binary cache with one narinfo for each accepted path.

    A narinfo has the hash, the size and the references of the copy of
    this store, thus `copy-sigs` does not skip it. nix refuses a narinfo
    without `URL`, but `copy-sigs` does not read the NAR.

    Raises:
        SignatureError: A NAR hash is not a SHA-256 SRI hash.
    """
    (directory / "nix-cache-info").write_text(f"StoreDir: {STORE_DIR}\n")
    for path, sigs in accepted.items():
        info = closure[path]
        hash_part = Path(path).name.partition("-")[0]
        lines = _narinfo_lines(info, hash_part=hash_part, signatures=sigs)
        (directory / f"{hash_part}.narinfo").write_text("".join(lines))


def _narinfo_lines(
    info: PathInfo, *, hash_part: str, signatures: Sequence[str]
) -> Iterator[str]:
    references = " ".join(Path(ref).name for ref in info.references)
    yield f"StorePath: {info.path}\n"
    yield f"URL: nar/{hash_part}.nar\n"
    yield "Compression: none\n"
    yield f"NarHash: {nar_hash_nix32(info.nar_hash)}\n"
    yield f"NarSize: {info.nar_size}\n"
    yield f"References: {references}\n"
    for sig in signatures:
        yield f"Sig: {sig}\n"
