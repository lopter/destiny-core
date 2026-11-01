# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Helpers that the test suites use to drive a socket handler.

Production code must not import this package, and a ruff rule refuses
such an import. Do not import a service or a test library here.
"""

from .frames import frames
from .sockets import drive, pair

__all__ = ["drive", "frames", "pair"]
