# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The garbage collection roots on a receiver.

A closure that `nix copy` sent has no root, thus the next collection
deletes it from the cache. This module keeps numbered roots for the last
closures of each zone machine, and removes the oldest root.
"""

import contextlib
import fcntl
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

from . import config


class GcRootError(Exception):
    """The agent cannot add a root."""


def register(cfg: config.Config, machine: str, toplevel: str) -> int:
    """Add a root for `toplevel` of `machine`, and remove the old roots.

    If an older root already pins `toplevel`, a new root replaces it.
    Thus, the next pruning does not remove the closure.

    Returns:
        The number of the root, which is always the newest.

    Raises:
        GcRootError: The agent cannot create or lock the directory, or it
            cannot create the root.
    """
    directory = machine_dir(cfg, machine)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as ex:
        raise GcRootError(f"could not create {directory}: {ex}") from ex
    with _locked(directory):
        existing = _existing(directory)
        previous = _generation_of(directory, existing, toplevel)
        if previous is not None and previous == existing[-1]:
            return previous
        generation = (existing[-1] + 1) if existing else 1
        add_root(directory / str(generation), toplevel)
        # Remove the old link after the new one, thus a root always pins
        # the closure.
        if previous is not None:
            (directory / str(previous)).unlink(missing_ok=True)
        _prune(cfg, directory)
        return generation


def add_root(link: Path, toplevel: str) -> None:
    """Make `link` a root for `toplevel` with `nix-store --add-root`.

    Do not use a plain symlink. A running collection already has its list
    of roots, but it obeys the temporary root that nix adds first.

    The command uses no substituter, thus a path that is not valid fails
    and nix does not fetch it.

    Raises:
        GcRootError: `nix-store` failed.
    """
    proc = subprocess.run(
        [
            "nix-store",
            "--option",
            "substituters",
            "",
            "--realise",
            "--add-root",
            str(link),
            toplevel,
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix-store exited {proc.returncode}"
        raise GcRootError(f"could not root {toplevel} at {link}: {stderr}")


def machine_dir(cfg: config.Config, machine: str) -> Path:
    """Return the directory of the roots of `machine`."""
    return cfg.gc_roots_dir / machine


@contextlib.contextmanager
def _locked(directory: Path) -> Iterator[None]:
    """Lock the roots directory of one machine.

    Two pipelines can add a root for the same machine at the same time.
    The lock is on the directory, thus it adds no file to it.

    Raises:
        GcRootError: The agent cannot open the directory.
    """
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as ex:
        raise GcRootError(f"could not lock {directory}: {ex}") from ex
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _generation_of(
    directory: Path, existing: list[int], toplevel: str
) -> int | None:
    """Return the number of the root that points to `toplevel`, or None."""
    for generation in existing:
        try:
            if (directory / str(generation)).readlink() == Path(toplevel):
                return generation
        except OSError:
            continue
    return None


def _existing(directory: Path) -> list[int]:
    return sorted(
        int(p.name)
        for p in directory.iterdir()
        if p.name.isascii() and p.name.isdigit()
    )


def _prune(cfg: config.Config, directory: Path) -> None:
    """Keep the newest roots and remove the others."""
    existing = _existing(directory)
    for generation in existing[: -cfg.generations_kept]:
        (directory / str(generation)).unlink(missing_ok=True)
