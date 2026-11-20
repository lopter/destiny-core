# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Builders that do not depend on a codebase.

Codebases declare the builders for their machines and evaluations.
"""

from . import dummy, hold

__all__ = [
    "dummy",
    "hold",
]
