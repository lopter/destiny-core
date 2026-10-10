# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from pathlib import Path
from typing import NamedTuple


class MainOptions(NamedTuple):
    socket_name: str
    socket_path: Path


class AuthenticateResponse(NamedTuple):
    ok: bool
    real_name: str
    local_only: bool
