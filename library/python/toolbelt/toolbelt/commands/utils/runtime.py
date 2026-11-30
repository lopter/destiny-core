# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import os


def user_dir() -> str:
    """First existing + writable tmpfs runtime dir for ephemeral secrets.

    The commands that use it are operator-run (non-root), so a private key
    cannot go in /run (root-only-writable). XDG_RUNTIME_DIR (= /run/user/$uid)
    is a user-owned mode-700 tmpfs and is the right home; /run itself only
    when we are actually root. The key still never touches persistent storage.
    """
    candidates = [
        os.environ.get("XDG_RUNTIME_DIR"),
        f"/run/user/{os.getuid()}",
    ]
    if os.getuid() == 0:
        candidates.append("/run")
    for d in candidates:
        if d and os.path.isdir(d) and os.access(d, os.W_OK):
            return d
    raise click.ClickException(
        "No writable runtime tmpfs found for a private key. Run this command "
        "inside a user login session so XDG_RUNTIME_DIR is set (the key is "
        "generated on tmpfs, never on disk)."
    )
