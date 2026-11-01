# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Re-export the concerns of the master.

The names load on first use. Thus `settings`, `constants` and the table
modules do not need buildbot when you import them.
"""

import importlib
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import authz, builders, changes, schedulers, workers

__all__ = [
    "authz",
    "builders",
    "changes",
    "schedulers",
    "workers",
]


def __getattr__(name: str) -> ModuleType:
    """Import a concern the first time that a caller uses its name."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f".{name}", __name__)
    globals()[name] = module
    return module
