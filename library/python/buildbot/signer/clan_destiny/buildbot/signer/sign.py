# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Sign a recorded output path with the keys of the selected policy.

`nix store sign` runs on this host, and signs the paths in the store of
the build host over `ssh-ng://`. The private key stays on this host.
"""

import os
import shlex
import subprocess
import time
from pathlib import Path

from . import config


class SigningError(Exception):
    pass


def sign(*, cfg: config.Config, policy: config.Policy, toplevel: str) -> None:
    """Sign each path in the closure of `toplevel`.

    The key files come only from `policy`, never from `cfg`. One process
    can read the keys of all the policies, thus this rule keeps the
    policies separate. The function runs `nix store sign` one time for
    each key file.

    `--recursive` is necessary. A signature covers one store object, thus
    a receiver refuses the paths that the signer did not sign.

    `nix store sign` signs the hash that the store gives. Thus the signer
    uses only the store that it connected to itself.

    Raises:
        SigningError: `nix store sign` failed, or did not finish in time.
    """
    # All the key files share one timeout. With one timeout for each key
    # file, a rotation can exceed the deadline of the caller.
    deadline = time.monotonic() + cfg.sign_timeout_sec
    for key_file in policy.secret_key_paths:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SigningError(
                f"signing {toplevel} did not finish within "
                f"{cfg.sign_timeout_sec} seconds; "
                f"{len(policy.secret_key_paths)} key(s) to apply"
            )
        _sign_with(
            cfg=cfg,
            key_file=key_file,
            toplevel=toplevel,
            timeout_sec=remaining,
        )


def _sign_with(
    *, cfg: config.Config, key_file: Path, toplevel: str, timeout_sec: float
) -> None:
    env = os.environ.copy()
    env["NIX_SSHOPTS"] = shlex.join(cfg.build_host.ssh_options())
    try:
        proc = subprocess.run(
            [
                "nix",
                "store",
                "sign",
                "--store",
                cfg.build_host.store_uri(),
                "--key-file",
                str(key_file),
                "--recursive",
                toplevel,
            ],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout_sec,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as ex:
        raise SigningError(
            f"signing {toplevel} with {key_file} did not finish within "
            f"the {timeout_sec:.0f} seconds left of {cfg.sign_timeout_sec}"
        ) from ex
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise SigningError(
            f"could not sign {toplevel} with {key_file}: {stderr}"
        )
