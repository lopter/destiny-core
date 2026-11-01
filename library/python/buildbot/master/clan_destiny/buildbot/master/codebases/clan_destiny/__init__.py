# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The clan-destiny fleet, as a codebase of this master.

The modules of this package know the machines of the fleet. A module that
is correct for any codebase is in the `master` package.
"""

import importlib
from collections.abc import Iterator
from types import ModuleType
from typing import TYPE_CHECKING

# These imports are for the type checker only, because Python 3.14 does
# not evaluate an annotation when it defines a function. Do not move them
# out: this module must not import buildbot when it is imported.
if TYPE_CHECKING:
    import buildbot.config.builder
    import buildbot.schedulers.base  # noqa: TC004

    from . import (
        authz,
        builders,
        constants,
        filters,
        schedulers,
        settings,
        tables,
    )

__all__ = [
    "authz",
    "builders",
    "constants",
    "filters",
    "initialize",
    "schedulers",
    "settings",
    "tables",
]

#: The names in `__all__` that `__getattr__` imports on first use. Thus
#: `settings` and `tables` are available without buildbot.
_SUBMODULES = frozenset(__all__) - {"initialize"}


def initialize() -> tuple[
    Iterator[buildbot.config.builder.BuilderConfig],
    Iterator[buildbot.schedulers.base.ReconfigurableBaseScheduler],
]:
    """Return the builders and the schedulers of this codebase.

    This function reads and cross-checks the two tables first. Thus a bad
    table fails the reconfiguration, and the master keeps its previous
    configuration. Initialize the workers before you call this function.

    Raises:
        tables.Error: A table is missing, not valid, or does not agree
            with the other table.
    """
    # A global lookup of a lazy submodule does not call the `__getattr__`
    # of this package. Thus import it here.
    from . import builders, schedulers, tables

    tables.SigningPolicies.cross_check()
    return (builders.initialize(), schedulers.initialize())


def __getattr__(name: str) -> ModuleType:
    """Import a submodule the first time that a caller names it."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f".{name}", __name__)
    globals()[name] = module
    return module
