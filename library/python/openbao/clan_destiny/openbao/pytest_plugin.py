# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The pytest fixtures of `clan_destiny.openbao.testing`.

A package gets them with one line in its top `conftest.py`:

    pytest_plugins = ["clan_destiny.openbao.pytest_plugin"]

pytest must be the first to import this module, or it cannot rewrite the
`assert` statements of the module, and it warns. What a test or a
`conftest.py` imports is thus in `clan_destiny.openbao.testing`."""

import pytest

from collections.abc import Iterator

from clan_destiny.openbao import testing


@pytest.fixture
def bao_dev() -> Iterator[testing.BaoDev]:
    """A development OpenBao with no TLS, new for each test."""
    with testing.dev_server(tls_cert_dir=None) as server:
        yield server
