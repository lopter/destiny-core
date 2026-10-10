# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Integration tests for ssh_ca.Client against a real OpenBao (spec AR-1§7.3).

Proves the trust inversion: the client no longer chooses `force-command` (it
is the role default), and a client that *tries* to set a critical option is
rejected by `allowed_critical_options = "none"` (AR-1§6.3).
"""

import subprocess

import pytest

from clan_destiny.backups import ssh_ca


def test_issue_certificate_uses_role_force_command(
    ssh_ca_client: ssh_ca.Client,
    signer_force_command: str,
    test_username: str,
) -> None:
    key_id = "test-certificate-id"
    # issue_cert no longer takes a `command` argument (AR-1§4.3).
    with ssh_ca_client.issue_cert(
        key_id, valid_principals=[test_username]
    ) as cert_path:
        info = subprocess.run(
            ["ssh-keygen", "-L", "-f", str(cert_path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    assert f'Key ID: "{key_id}"' in info
    assert "ssh-ed25519-cert-v01@openssh.com user certificate" in info
    assert test_username in info
    # force-command now comes from the ROLE default, not the client.
    assert f"force-command {signer_force_command}" in info


def test_client_cannot_override_force_command(
    ssh_ca_client: ssh_ca.Client,
) -> None:
    """AR-1§6.3 end-to-end: a caller-supplied critical option is rejected.

    `allowed_critical_options = "none"` makes the allowlist a non-matching
    sentinel, so any supplied `critical_options` fails OpenBao validation.
    """
    with pytest.raises(Exception):
        # Reach past the public issue_cert API (which deliberately sends no
        # critical_options) straight to the signing call, to prove the
        # server rejects an override even when one is sent.
        ssh_ca_client._vault.secrets.ssh.sign_ssh_key(
            ssh_ca_client._signer_role,
            ssh_ca_client._public_key.read_text(),
            cert_type="user",
            valid_principals="root",
            critical_options={"force-command": "/bin/sh"},
            mount_point=ssh_ca_client._mount_point,
        )
