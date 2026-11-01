# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""An autouse fixture that installs the master settings for each test.

This module does not import buildbot, so a test that needs no master
runs without one.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from clan_destiny.buildbot.master import settings as master_settings

from . import fixtures

DATA = fixtures.DATA


@pytest.fixture(autouse=True)
def settings(tmp_path: Path) -> Iterator[master_settings.Settings]:
    """Write the settings files, and install the settings for one test."""
    with fixtures.installed(tmp_path / "settings") as built:
        yield built
