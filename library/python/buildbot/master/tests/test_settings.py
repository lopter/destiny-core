# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import contextlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from clan_destiny.buildbot.master import settings as master_settings

from . import fixtures

RUNNING = f"/nix/store/{'a' * 32}-clan-destiny-buildbot-master.json"
INSTALLED = f"/nix/store/{'b' * 32}-clan-destiny-buildbot-master.json"


@pytest.fixture
def fresh_running_generation() -> Iterator[None]:
    master_settings.running_generation.cache_clear()
    yield
    master_settings.running_generation.cache_clear()


def test_the_running_generation_does_not_change_with_the_environment(
    monkeypatch: pytest.MonkeyPatch, fresh_running_generation: None
) -> None:
    monkeypatch.setenv(master_settings.SETTINGS_PATH_VARIABLE, RUNNING)
    assert master_settings.running_generation() == RUNNING
    monkeypatch.setenv(master_settings.SETTINGS_PATH_VARIABLE, INSTALLED)
    assert master_settings.running_generation() == RUNNING


def test_a_master_without_the_variable_has_no_running_generation(
    monkeypatch: pytest.MonkeyPatch, fresh_running_generation: None
) -> None:
    monkeypatch.delenv(master_settings.SETTINGS_PATH_VARIABLE, raising=False)
    with pytest.raises(
        master_settings.Error, match=master_settings.SETTINGS_PATH_VARIABLE
    ):
        master_settings.running_generation()


class InstalledCase(NamedTuple):
    content: str | None
    outcome: contextlib.AbstractContextManager[object]
    generation: str | None


_KEY = r"`host\.installedGenerationPath`"

_INSTALLED_CASES: dict[str, InstalledCase] = {
    "surrounded-by-whitespace": InstalledCase(
        content=f"  {INSTALLED}\n",
        outcome=contextlib.nullcontext(),
        generation=INSTALLED,
    ),
    "missing": InstalledCase(
        content=None,
        outcome=pytest.raises(
            master_settings.Error, match=f"{_KEY}.*cannot be read"
        ),
        generation=None,
    ),
    "empty": InstalledCase(
        content="\n",
        outcome=pytest.raises(
            master_settings.Error, match=f"{_KEY}.*not the absolute path"
        ),
        generation=None,
    ),
    "relative": InstalledCase(
        content="clan-destiny-buildbot-master.json",
        outcome=pytest.raises(
            master_settings.Error, match=f"{_KEY}.*not the absolute path"
        ),
        generation=None,
    ),
}


@pytest.fixture
def installed_generation_path(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "installed"
    host = {
        "machine": fixtures.MASTER_MACHINE,
        "installedGenerationPath": str(path),
    }
    with fixtures.installed(tmp_path / "settings-alt", host=host):
        yield path


@pytest.mark.parametrize(
    ("content", "outcome", "generation"),
    tuple(_INSTALLED_CASES.values()),
    ids=tuple(_INSTALLED_CASES),
)
def test_read_installed_generation(
    installed_generation_path: Path,
    content: str | None,
    outcome: contextlib.AbstractContextManager[object],
    generation: str | None,
) -> None:
    if content is not None:
        installed_generation_path.write_text(content)
    with outcome:
        assert master_settings.read_installed_generation() == generation


def test_an_unreadable_installed_generation_names_the_file(
    installed_generation_path: Path,
) -> None:
    with pytest.raises(master_settings.Error) as raised:
        master_settings.read_installed_generation()
    assert str(installed_generation_path) in str(raised.value)


def _without_host(tree: dict[str, Any]) -> None:
    del tree["host"]


def _without_machine(tree: dict[str, Any]) -> None:
    tree["host"]["machine"] = ""


def _without_installed_generation(tree: dict[str, Any]) -> None:
    del tree["host"]["installedGenerationPath"]


_HOST_EDITS: dict[str, Callable[[dict[str, Any]], None]] = {
    "no-host": _without_host,
    "empty-machine": _without_machine,
    "no-installed-generation": _without_installed_generation,
}


@pytest.mark.parametrize(
    "edit", tuple(_HOST_EDITS.values()), ids=tuple(_HOST_EDITS)
)
def test_the_host_of_the_master_is_required(
    tmp_path: Path, edit: Callable[[dict[str, Any]], None]
) -> None:
    rendered = fixtures.write(tmp_path / "settings")
    tree = json.loads(rendered.read_text())
    edit(tree)
    rendered.write_text(json.dumps(tree))
    with pytest.raises(master_settings.Error, match="host"):
        master_settings.Settings.from_path(rendered)
