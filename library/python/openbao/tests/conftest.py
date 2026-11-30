# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import pytest

from collections.abc import Iterator
from pathlib import Path

from clan_destiny.openbao import testing

pytest_plugins = ["clan_destiny.openbao.pytest_plugin"]


@pytest.fixture
def bao_dev_tls(tmp_path: Path) -> Iterator[testing.BaoDev]:
    """A development OpenBao with TLS, new for each test."""
    cert_dir = tmp_path / "tls"
    cert_dir.mkdir()
    with testing.dev_server(tls_cert_dir=cert_dir) as server:
        yield server
