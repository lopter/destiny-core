# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the numbering and the pruning of the roots on a receiver.

Most tests replace `add_root` with a plain symlink.
"""

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.deploy_agent import config, gcroots

from . import fixtures

DATA = fixtures.DATA

MACHINE = "nsrv-aaa-shared"
HASH = "0" * 32


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    """Return the fixture configuration, with its roots in `tmp_path`."""
    payload = json.loads((DATA / "config.json").read_text())
    payload["gcRootsDir"] = str(tmp_path / "gcroots")
    return config.Config.model_validate_json(json.dumps(payload))


def _symlink_roots(*, roots: int) -> None:
    """Replace `nix-store --add-root` with a plain symlink.

    Args:
        roots: The number of roots that the test adds.
    """

    def add_root(link: Path, toplevel: str) -> None:
        link.symlink_to(toplevel)

    expect(gcroots).add_root.and_return_result_of(add_root).exactly(roots)


def _toplevel(suffix: str) -> str:
    return f"/nix/store/{HASH}-nixos-system-{MACHINE}-{suffix}"


def _pinned(cfg: config.Config) -> dict[str, Path]:
    directory = gcroots.machine_dir(cfg, MACHINE)
    return {link.name: link.readlink() for link in directory.iterdir()}


def test_the_same_closure_is_pinned_once(cfg: config.Config) -> None:
    """The same closure two times gets one root, not two."""
    _symlink_roots(roots=1)
    first = gcroots.register(cfg, MACHINE, _toplevel("a"))
    again = gcroots.register(cfg, MACHINE, _toplevel("a"))

    assert again == first
    assert _pinned(cfg) == {"1": Path(_toplevel("a"))}


def test_a_different_closure_takes_a_new_generation(
    cfg: config.Config,
) -> None:
    _symlink_roots(roots=2)
    assert gcroots.register(cfg, MACHINE, _toplevel("a")) == 1
    assert gcroots.register(cfg, MACHINE, _toplevel("b")) == 2


def test_pruning_keeps_that_many_distinct_closures(cfg: config.Config) -> None:
    _symlink_roots(roots=5)
    for suffix in "abcde":
        gcroots.register(cfg, MACHINE, _toplevel(suffix))

    pinned = set(_pinned(cfg).values())
    assert len(pinned) == cfg.generations_kept
    # The newest by number, not by the order of the directory entries.
    assert Path(_toplevel("e")) in pinned
    assert Path(_toplevel("a")) not in pinned


def test_a_closure_copied_again_becomes_the_newest(cfg: config.Config) -> None:
    """An older closure that arrives again gets the newest root."""
    _symlink_roots(roots=5)
    for suffix in "abc":
        gcroots.register(cfg, MACHINE, _toplevel(suffix))

    assert gcroots.register(cfg, MACHINE, _toplevel("a")) == 4
    gcroots.register(cfg, MACHINE, _toplevel("d"))

    assert _pinned(cfg) == {
        "3": Path(_toplevel("c")),
        "4": Path(_toplevel("a")),
        "5": Path(_toplevel("d")),
    }


def test_the_newest_closure_copied_again_keeps_its_slot(
    cfg: config.Config,
) -> None:
    _symlink_roots(roots=2)
    gcroots.register(cfg, MACHINE, _toplevel("a"))
    gcroots.register(cfg, MACHINE, _toplevel("b"))

    assert gcroots.register(cfg, MACHINE, _toplevel("b")) == 2
    assert set(_pinned(cfg)) == {"1", "2"}


def test_a_link_that_is_not_a_number_is_left_alone(cfg: config.Config) -> None:
    """The pruning ignores an entry that is not a number."""
    _symlink_roots(roots=5)
    directory = gcroots.machine_dir(cfg, MACHINE)
    directory.mkdir(parents=True)
    (directory / "pinned-by-hand").symlink_to(_toplevel("kept"))

    for suffix in "abcde":
        gcroots.register(cfg, MACHINE, _toplevel(suffix))

    assert (directory / "pinned-by-hand").readlink() == Path(_toplevel("kept"))


def test_the_link_is_made_by_nix_without_substituters(
    tmp_path: Path,
) -> None:
    """`add_root` runs `nix-store --add-root` without substituters."""
    link = tmp_path / "1"
    toplevel = _toplevel("a")
    completed: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(
        args=[], returncode=0
    )
    expect(subprocess).run.with_args(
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
    ).and_return(completed).once()

    gcroots.add_root(link, toplevel)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any directory")
def test_a_directory_that_cannot_be_locked_is_an_error(
    cfg: config.Config,
) -> None:
    directory = gcroots.machine_dir(cfg, MACHINE)
    directory.mkdir(parents=True)
    # Without the read permission, `open` of the directory fails.
    directory.chmod(0o300)
    expect(gcroots).add_root.never()
    try:
        with pytest.raises(gcroots.GcRootError, match="could not lock"):
            gcroots.register(cfg, MACHINE, _toplevel("a"))
    finally:
        directory.chmod(0o700)


def test_a_failed_link_is_an_error(tmp_path: Path) -> None:
    link = tmp_path / "1"
    toplevel = _toplevel("a")
    failed = subprocess.CompletedProcess(
        args=[], returncode=1, stderr="path is not valid\n"
    )
    expect(subprocess).run.with_args_validator(
        _is_add_root(link=link, toplevel=toplevel)
    ).and_return(failed).once()

    with pytest.raises(gcroots.GcRootError, match="path is not valid"):
        gcroots.add_root(link, toplevel)


def _is_add_root(*, link: Path, toplevel: str) -> Callable[..., bool]:
    """Return a validator that accepts `nix-store` that makes `link` a root
    for `toplevel`."""

    def validator(argv: list[str], **kwargs: object) -> bool:
        return argv[:1] == ["nix-store"] and argv[-3:] == [
            "--add-root",
            str(link),
            toplevel,
        ]

    return validator
