# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Run cfssl, and correct the label of the Ed25519 keys that it writes.

cfssl labels an Ed25519 private key `Ed25519 PRIVATE KEY`, which is not a
valid PEM type. OpenSSL, nginx and pyOpenSSL refuse that label. The body
is PKCS#8, thus the label `PRIVATE KEY` is the only change necessary.
"""

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

#: The label that cfssl writes for an Ed25519 key, and the correct label.
ED25519_LABEL = "Ed25519 PRIVATE KEY"
PRIVATE_LABEL = "PRIVATE KEY"


def genkey(*, csr: dict[str, Any]) -> dict[str, str]:
    """Create a self-signed certificate authority.

    Returns:
        The `cert` and the `key`, with the key label corrected.

    Raises:
        RuntimeError: cfssl failed or returned an incorrect result.
    """
    return _run(args=["genkey", "-initca=true", "-"], csr=csr)


def gencert(
    *,
    csr: dict[str, Any],
    ca_cert: str,
    ca_key: str,
    profile: str,
    expiry: str,
    usages: list[str],
) -> dict[str, str]:
    """Issue one leaf certificate from a certificate authority.

    cfssl reads the authority files from paths, thus this function writes
    them to a temporary directory.

    Returns:
        The `cert` and the `key`, with the key label corrected.

    Raises:
        RuntimeError: cfssl failed or returned an incorrect result.
    """
    config = {
        "signing": {
            "default": {"expiry": expiry},
            "profiles": {
                profile: {"expiry": expiry, "usages": usages},
            },
        }
    }
    with tempfile.TemporaryDirectory(suffix="clan-destiny-toolbelt") as name:
        directory = Path(name)
        ca_cert_path = directory / "ca.pem"
        ca_cert_path.write_text(ca_cert, encoding="utf-8")
        ca_key_path = directory / "ca-key.pem"
        ca_key_path.write_text(ca_key, encoding="utf-8")
        config_path = directory / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        return _run(
            args=[
                "gencert",
                "-ca",
                str(ca_cert_path),
                "-ca-key",
                str(ca_key_path),
                "-config",
                str(config_path),
                "-profile",
                profile,
                "-",
            ],
            csr=csr,
        )


def certificate_signing_request(
    *,
    common_name: str,
    algo: str,
    size: int | None = None,
    hosts: list[str] | None = None,
    expiry: str | None = None,
    names: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Return the JSON request that cfssl reads on standard input.

    Do not give `size` for Ed25519. For ECDSA, `size` selects the curve.
    """
    key: dict[str, Any] = {"algo": algo}
    if size is not None:
        key["size"] = size
    csr: dict[str, Any] = {"CN": common_name, "key": key}
    if hosts is not None:
        csr["hosts"] = hosts
    if names is not None:
        csr["names"] = [{k: v for k, v in names.items() if v is not None}]
    if expiry is not None:
        csr["ca"] = {"expiry": expiry}
    return csr


def normalize_private_key(pem: str) -> str:
    """Replace the Ed25519 key label of cfssl with `PRIVATE KEY`.

    The function does not change the keys of other algorithms.
    """
    return pem.replace(ED25519_LABEL, PRIVATE_LABEL)


def _run(*, args: list[str], csr: dict[str, Any]) -> dict[str, str]:
    proc = subprocess.run(
        ["cfssl", *args],
        input=json.dumps(csr),
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"cfssl exited {proc.returncode}"
        raise RuntimeError(f"cfssl {args[0]} failed: {stderr}")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise RuntimeError(f"cfssl {args[0]} did not return JSON: {ex}") from ex
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"cfssl {args[0]} returned {type(payload).__name__} where an "
            "object with `cert` and `key` was expected"
        )
    missing = sorted({"cert", "key"} - set(payload))
    if missing:
        raise RuntimeError(
            f"cfssl {args[0]} returned no {', '.join(missing)}; the "
            "certificate signing request was accepted but produced "
            "nothing usable"
        )
    return {
        "cert": str(payload["cert"]),
        "key": normalize_private_key(str(payload["key"])),
    }
