# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Parse the presented SSH certificate from `SSH_USER_AUTH` (spec AR-1§3.2).

Returns BOTH the certificate's embedded host key (field 3, the caller
identity) and its signature/CA key (field 13, the CA pin), each as the
base64 authorized-keys body that appears in the respective `.pub` file.
"""

import base64
import struct

from pathlib import Path
from typing import NamedTuple


class InvalidAuthInfo(Exception):
    pass


class CertAuthInfo(NamedTuple):
    # base64 body of "ssh-ed25519" || pk (the cert's embedded host key,
    # field 3); equals the 2nd token of an `ssh-ed25519 AAAA…` line and the
    # key into config.ssh.known_hosts (AR-1§1.5, AR-1§3.3).
    host_key: str
    # base64 body of the cert's signature key (field 13); equals the 2nd
    # token of the backups CA `.pub` file (AR-1§3.3).
    ca_key: str


_ED25519_CERT = b"ssh-ed25519-cert-v01@openssh.com"


def parse(file: Path) -> CertAuthInfo:
    """Parse the publickey-certificate line of an ExposeAuthInfo
    `SSH_USER_AUTH` file.

    `SSH_USER_AUTH` has one line per successful auth method; find the line
    that begins `publickey ssh-ed25519-cert-v01@openssh.com ` (do not assume
    a single line). Raise InvalidAuthInfo if there is no ed25519
    publickey-certificate line.
    """
    cert_b64: str | None = None
    for line in file.read_text().splitlines():
        match line.split(" "):
            case ["publickey", "ssh-ed25519-cert-v01@openssh.com", blob, *_]:
                cert_b64 = blob
                break
    if cert_b64 is None:
        raise InvalidAuthInfo(
            "no ed25519 publickey-certificate line in SSH_USER_AUTH"
        )

    try:
        data = base64.b64decode(cert_b64)
    except Exception as e:  # noqa: BLE001
        raise InvalidAuthInfo(
            f"SSH_USER_AUTH certificate is not valid base64: {e}"
        ) from e

    offset = 0
    cert_type, offset = read_string(data, offset)  # field 1: key type
    if cert_type != _ED25519_CERT:
        raise InvalidAuthInfo(f"expected {_ED25519_CERT!r}, got {cert_type!r}")
    _, offset = read_string(data, offset)  # field 2: nonce
    pk, offset = read_string(data, offset)  # field 3: pk
    if len(pk) != 32:
        raise InvalidAuthInfo(
            f"expected a 32-byte ed25519 key, got {len(pk)} bytes"
        )

    # Skip fields 4-12: serial(u64) type(u32) key-id(str) principals(str)
    # valid-after(u64) valid-before(u64) critical-options(str)
    # extensions(str) reserved(str).
    offset += 8 + 4  # serial, type
    for _ in range(2):  # key id, principals
        _, offset = read_string(data, offset)
    offset += 8 + 8  # valid after, before
    for _ in range(3):  # crit-opts, exts, reserved
        _, offset = read_string(data, offset)

    sig_key, _ = read_string(data, offset)  # field 13: CA key

    return CertAuthInfo(
        host_key=_authorized_key_body(b"ssh-ed25519", pk),
        ca_key=base64.b64encode(sig_key).decode("ascii"),
    )


def _authorized_key_body(key_type: bytes, pk: bytes) -> str:
    wire = (
        struct.pack(">I", len(key_type))
        + key_type
        + struct.pack(">I", len(pk))
        + pk
    )
    return base64.b64encode(wire).decode("ascii")


def read_string(data: bytes, offset: int) -> tuple[bytes, int]:
    """Read an SSH string (RFC 4251 section 5) from data at offset.

    Returns the string value and the new offset after the string.
    """
    if offset + 4 > len(data):
        raise InvalidAuthInfo(
            f"Invalid `SSH_USER_AUTH`: expected 4 bytes for string length "
            f"at offset {offset}, got {len(data) - offset}"
        )
    (length,) = struct.unpack_from(">I", data, offset)
    offset += 4
    if offset + length > len(data):
        raise InvalidAuthInfo(
            f"Invalid `SSH_USER_AUTH`: expected {length} bytes for string "
            f"at offset {offset}, got {len(data) - offset}"
        )
    return data[offset : offset + length], offset + length
