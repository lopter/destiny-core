# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The click commands of the deploy agent, one module for each command.

Do not move the commands into the package root. There, a command can
hide a submodule with the same name.
"""

from .reconcile_signatures import reconcile_signatures
from .serve import serve
from .validate_config import validate_config
from .verify import verify

__all__ = (
    "reconcile_signatures",
    "serve",
    "validate_config",
    "verify",
)
