# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the extended certificate parser (spec AR-1§3.2, AR-1§7.5).

Uses the conftest CA (`ssh_ca_keys`) and host (`ssh_host_keys`) keypairs to
mint a real user certificate with `ssh-keygen -s`, then asserts
`auth_info.parse` recovers BOTH the embedded host key (field 3) and the
signing CA key (field 13) as the base64 bodies in the respective `.pub`
files.
"""

import subprocess

import pytest

from pathlib import Path

from clan_destiny.backups.sshd_agent import auth_info
from tests.conftest import SSHKeyPair


def _sign(ca: SSHKeyPair, host: SSHKeyPair, principal: str) -> tuple[str, str]:
    subprocess.run(
        [
            "ssh-keygen",
            "-s",
            str(ca.priv_path),
            "-I",
            "test-id",
            "-n",
            principal,
            "-V",
            "+1h",
            str(host.pub_path),
        ],
        check=True,
        capture_output=True,
    )
    cert_file = host.pub_path.with_name(host.priv_path.name + "-cert.pub")
    cert_type, cert_b64 = cert_file.read_text().split()[:2]
    return cert_type, cert_b64


def test_parse_extracts_host_and_ca_keys(
    tmp_path: Path,
    ssh_ca_keys: SSHKeyPair,
    ssh_host_keys: SSHKeyPair,
    test_username: str,
) -> None:
    cert_type, cert_b64 = _sign(ssh_ca_keys, ssh_host_keys, test_username)

    user_auth = tmp_path / "ssh_user_auth"
    # ExposeAuthInfo format: one line per method; here the cert line.
    user_auth.write_text(f"publickey {cert_type} {cert_b64}\n")

    info = auth_info.parse(user_auth)
    assert info.host_key == ssh_host_keys.pub.split()[1]
    assert info.ca_key == ssh_ca_keys.pub.split()[1]


def test_parse_finds_cert_among_multiple_lines(
    tmp_path: Path,
    ssh_ca_keys: SSHKeyPair,
    ssh_host_keys: SSHKeyPair,
    test_username: str,
) -> None:
    cert_type, cert_b64 = _sign(ssh_ca_keys, ssh_host_keys, test_username)
    user_auth = tmp_path / "ssh_user_auth"
    user_auth.write_text(f"hostbased x y\npublickey {cert_type} {cert_b64}\n")
    assert auth_info.parse(user_auth).ca_key == ssh_ca_keys.pub.split()[1]


def test_parse_rejects_non_ed25519(tmp_path: Path) -> None:
    user_auth = tmp_path / "ssh_user_auth"
    user_auth.write_text("publickey ssh-rsa-cert-v01@openssh.com AAAAB3Nz...\n")
    with pytest.raises(auth_info.InvalidAuthInfo):
        auth_info.parse(user_auth)
