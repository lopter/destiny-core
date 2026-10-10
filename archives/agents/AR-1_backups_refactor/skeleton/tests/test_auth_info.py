# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the extended certificate parser (spec §3.2, §7.5).

Uses the conftest CA (`ssh_ca_keys`) and host (`ssh_host_keys`) keypairs to mint
a real user certificate with `ssh-keygen -s`, then asserts `auth_info.parse`
recovers BOTH the embedded host key (field 3) and the signing CA key (field 13)
as the base64 bodies that appear in the respective `.pub` files.
"""

import subprocess

import pytest

from clan_destiny.backups.sshd_agent import auth_info


def test_parse_extracts_host_and_ca_keys(tmp_path, ssh_ca_keys, ssh_host_keys, test_username):
    # Sign ssh_host_keys.pub with the CA -> <host>-cert.pub next to it.
    subprocess.run(
        ["ssh-keygen", "-s", str(ssh_ca_keys.priv_path), "-I", "test-id",
         "-n", test_username, "-V", "+1h", str(ssh_host_keys.pub_path)],
        check=True, capture_output=True,
    )
    cert_file = ssh_host_keys.pub_path.with_name(ssh_host_keys.priv_path.name + "-cert.pub")
    cert_type, cert_b64 = cert_file.read_text().split()[:2]

    user_auth = tmp_path / "ssh_user_auth"
    # ExposeAuthInfo format: one line per method; here the publickey-cert line.
    user_auth.write_text(f"publickey {cert_type} {cert_b64}\n")

    info = auth_info.parse(user_auth)
    assert info.host_key == ssh_host_keys.pub.split()[1]   # body of the signed host key
    assert info.ca_key == ssh_ca_keys.pub.split()[1]       # body of the CA public key


def test_parse_finds_cert_among_multiple_lines(tmp_path, ssh_ca_keys, ssh_host_keys, test_username):
    subprocess.run(
        ["ssh-keygen", "-s", str(ssh_ca_keys.priv_path), "-I", "id",
         "-n", test_username, "-V", "+1h", str(ssh_host_keys.pub_path)],
        check=True, capture_output=True,
    )
    cert_file = ssh_host_keys.pub_path.with_name(ssh_host_keys.priv_path.name + "-cert.pub")
    cert_type, cert_b64 = cert_file.read_text().split()[:2]
    user_auth = tmp_path / "ssh_user_auth"
    user_auth.write_text(f"hostbased x y\npublickey {cert_type} {cert_b64}\n")
    assert auth_info.parse(user_auth).ca_key == ssh_ca_keys.pub.split()[1]


def test_parse_rejects_non_ed25519(tmp_path):
    user_auth = tmp_path / "ssh_user_auth"
    user_auth.write_text("publickey ssh-rsa-cert-v01@openssh.com AAAAB3Nz...\n")
    with pytest.raises(auth_info.InvalidAuthInfo):
        auth_info.parse(user_auth)
