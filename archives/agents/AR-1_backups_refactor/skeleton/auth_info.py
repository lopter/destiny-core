# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton for clan_destiny/backups/sshd_agent/auth_info.py (spec §3.2).

Extends the baseline parser (auth_info.py:11-78) to return BOTH the certificate's
embedded host key (field 3) and its signature/CA key (field 13), as base64
authorized-keys bodies. `read_string` (baseline :61-78) is reused unchanged.
"""

import base64
import struct

from pathlib import Path
from typing import NamedTuple


class InvalidAuthInfo(Exception):
    pass


class CertAuthInfo(NamedTuple):
    # base64 body of "ssh-ed25519" || pk  (the cert's embedded host key, field 3);
    # equals the 2nd token of an `ssh-ed25519 AAAA…` line and the key into
    # config.ssh.known_hosts (§1.5, §3.3).
    host_key: str
    # base64 body of the cert's signature key (field 13); equals the 2nd token of
    # the backups CA `.pub` file (§3.3).
    ca_key: str


_ED25519_CERT = b"ssh-ed25519-cert-v01@openssh.com"


def parse(file: Path) -> CertAuthInfo:
    """Parse the publickey-certificate line of an ExposeAuthInfo SSH_USER_AUTH file.

    SSH_USER_AUTH has one line per successful auth method; find the line that
    begins `publickey ssh-ed25519-cert-v01@openssh.com ` (do NOT assume a single
    line, unlike the baseline at auth_info.py:16). Raise InvalidAuthInfo if there
    is no ed25519 publickey-certificate line.
    """
    cert_b64: str | None = None
    for line in file.read_text().splitlines():
        match line.split(" "):
            case ["publickey", "ssh-ed25519-cert-v01@openssh.com", blob, *_]:
                cert_b64 = blob
                break
    if cert_b64 is None:
        raise InvalidAuthInfo("no ed25519 publickey-certificate line in SSH_USER_AUTH")

    try:
        data = base64.b64decode(cert_b64)
    except Exception as e:  # noqa: BLE001
        raise InvalidAuthInfo(f"SSH_USER_AUTH certificate is not valid base64: {e}") from e

    offset = 0
    cert_type, offset = read_string(data, offset)      # field 1: key type
    if cert_type != _ED25519_CERT:
        raise InvalidAuthInfo(f"expected {_ED25519_CERT!r}, got {cert_type!r}")
    _, offset = read_string(data, offset)              # field 2: nonce
    pk, offset = read_string(data, offset)             # field 3: pk (host key)
    if len(pk) != 32:
        raise InvalidAuthInfo(f"expected a 32-byte ed25519 key, got {len(pk)} bytes")

    # Skip fields 4-12: serial(u64) type(u32) key-id(str) principals(str)
    # valid-after(u64) valid-before(u64) critical-options(str) extensions(str)
    # reserved(str). Use read_string for the string fields and fixed widths for
    # the integers (advance `offset` accordingly).
    offset += 8 + 4                                    # serial, type
    for _ in range(2):                                 # key id, valid principals
        _, offset = read_string(data, offset)
    offset += 8 + 8                                    # valid after, valid before
    for _ in range(3):                                 # critical options, extensions, reserved
        _, offset = read_string(data, offset)

    sig_key, _ = read_string(data, offset)             # field 13: signature key (CA)

    return CertAuthInfo(host_key=_authorized_key_body(b"ssh-ed25519", pk),
                        ca_key=base64.b64encode(sig_key).decode("ascii"))


def _authorized_key_body(key_type: bytes, pk: bytes) -> str:
    wire = struct.pack(">I", len(key_type)) + key_type + struct.pack(">I", len(pk)) + pk
    return base64.b64encode(wire).decode("ascii")


def read_string(data: bytes, offset: int) -> tuple[bytes, int]:
    # UNCHANGED from auth_info.py:61-78 (RFC 4251 §5 length-prefixed string,
    # with bounds checks raising InvalidAuthInfo).
    ...
