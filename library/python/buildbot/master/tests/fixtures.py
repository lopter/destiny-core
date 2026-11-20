# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Write the settings files of the master and of the clan-destiny codebase.

The tests read these files with `model_validate_json`, as the master
does. The keys are camel case, as Nix writes them.
"""

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    settings as codebase_settings_module,
)
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    tables,
)

DATA = Path(__file__).parent / "data"
MASTER_MACHINE = "nsrv-aaa-shared"
INSTALLED_GENERATION_PATH = "/run/buildbot-master-generation/installed"


def codebase_json(
    *, ownership: Path | None = None, signing_policies: Path | None = None
) -> dict[str, Any]:
    """Return the settings of the clan-destiny codebase.

    Args:
        ownership: The ownership table. The default is in `data/`.
        signing_policies: The signing policies table. The default is in
            `data/`.
    """
    return {
        "repository": "gitolite@git.example.invalid:clan-destiny",
        "tables": {
            "ownershipPath": str(ownership or DATA / "ownership.json"),
            "signingPoliciesPath": str(
                signing_policies or DATA / "signing-policies.json"
            ),
        },
        "services": {
            "evaluatorSocketPath": "/run/clan-evaluator/sock",
            "evaluatorClientTimeoutSec": 7995,
            "evaluatorStepMaxTimeSec": 8055,
        },
        "signer": {
            "host": "nsrv-bbb-signer",
            "user": "clan-signer",
            "identityPath": "/run/credentials/signer-caller",
            "knownHostsPath": "/etc/ssh/ssh_known_hosts",
        },
        "deploy": {
            "master": {
                "identityPath": "/run/credentials/master-deploy",
                "knownHostsPath": "/etc/ssh/ssh_known_hosts",
            },
            "worker": {
                "identityPath": "/run/credentials/worker-deploy",
                "knownHostsPath": "/etc/ssh/ssh_known_hosts",
            },
        },
    }


def master_json(codebase_path: Path) -> dict[str, Any]:
    """Return the settings of the master."""
    return {
        "web": {
            "url": "https://buildbot.example.invalid/",
            "title": "clan-destiny",
            "titleUrl": "https://example.invalid/",
            "socketPath": "/run/buildbot-master/www.sock",
            "authHeader": "X-Forwarded-User",
            "allowAnonymousRead": False,
            "emailDomain": "example.invalid",
        },
        "database": {
            "url": "postgresql+psycopg2:///buildbot-master?host=/run/postgresql",
        },
        "workers": {
            "pb": {
                "port": 62000,
                "certChainPath": "/run/credentials/pb-cert.pem",
                "keyPath": "/run/credentials/pb-key.pem",
            },
            "local": {"host": "nsrv-aaa-master"},
            "latent": {
                "host": "wks-aaa-builder",
                "passwordPath": str(DATA / "worker-password"),
                "wakeOnLan": {
                    "mac": "00:11:22:33:44:55",
                    "interface": "eth0",
                },
            },
        },
        "changeSource": {
            "passwordPath": str(DATA / "change-source-password"),
        },
        "host": {
            "machine": MASTER_MACHINE,
            "installedGenerationPath": INSTALLED_GENERATION_PATH,
        },
        "codebases": {"clan-destiny": str(codebase_path)},
    }


def write(
    directory: Path,
    *,
    ownership: Path | None = None,
    signing_policies: Path | None = None,
    **overrides: Any,
) -> Path:
    """Write the two settings files in `directory`.

    Args:
        overrides: Top-level sections that replace those of the master
            settings.

    Returns:
        The path of the master settings file.
    """
    directory.mkdir(parents=True, exist_ok=True)
    codebase_path = directory / "clan-destiny-codebase.json"
    codebase_path.write_text(
        json.dumps(
            codebase_json(
                ownership=ownership, signing_policies=signing_policies
            )
        )
    )
    master = master_json(codebase_path) | overrides
    master_path = directory / "clan-destiny-buildbot-master.json"
    master_path.write_text(json.dumps(master))
    return master_path


@contextlib.contextmanager
def installed(
    directory: Path, **kwargs: Any
) -> Iterator[master_settings.Settings]:
    """Write the settings, install them, and clear the caches.

    You can nest this context manager. The keyword arguments go to
    `write`.
    """
    built = master_settings.Settings.from_path(write(directory, **kwargs))
    forget()
    with master_settings.installed(built):
        yield built
    forget()


def forget() -> None:
    """Clear the cached tables and codebase settings.

    The tables in `data/` have a fixed path. Without this, two tests
    share one cached instance.
    """
    tables.forget()
    codebase_settings_module.forget()
