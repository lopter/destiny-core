# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Schedulers that do not depend on a codebase.

Codebases declare the push and triggerable schedulers.
"""

from . import force

__all__ = [
    "force",
]
