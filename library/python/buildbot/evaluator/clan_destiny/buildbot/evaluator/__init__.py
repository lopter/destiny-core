# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The client and the server of the evaluator socket.

The package exports the client only. The service imports the server
modules directly.
"""

from .client import Client, Error

__all__ = [
    "Client",
    "Error",
]
