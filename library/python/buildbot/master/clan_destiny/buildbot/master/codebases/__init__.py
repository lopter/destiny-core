# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The codebases of this master.

Each codebase is a subpackage. The functions here collect what each
codebase contributes to the master configuration.
"""

import importlib
from collections.abc import Iterator
from types import ModuleType
from typing import TYPE_CHECKING, Any

# These imports are for the type checker only, because Python 3.14 does
# not evaluate an annotation when it defines a function. Do not move them
# out: this module must not import buildbot when it is imported.
if TYPE_CHECKING:
    import buildbot.config.builder
    import buildbot.process.project
    import buildbot.schedulers.base
    import buildbot.www.authz  # noqa: TC004

    from . import clan_destiny

__all__ = [
    "authz",
    "clan_destiny",
    "codebaseGenerator",
    "initialize",
    "projects",
]

#: The names in `__all__` that `__getattr__` imports on first use.
_SUBMODULES = frozenset({"clan_destiny"})


def _codebase_by_repository() -> dict[str, str]:
    """Map the repository URL of each codebase to the codebase name.

    The URLs come from the settings, thus this function reads them at
    each call and not at import.
    """
    # A global lookup of a lazy submodule does not call the `__getattr__`
    # of this package. Thus import it here.
    from . import clan_destiny

    return {
        clan_destiny.settings.current().repository: clan_destiny.constants.CODEBASE,
    }


def codebaseGenerator(chdict: dict[str, Any]) -> str:
    """Return the codebase of a change, for `c['codebaseGenerator']`.

    Some repositories send changes but are not built. Such a change gets
    its repository URL as its codebase, thus no scheduler accepts it.
    This function does not raise, because it runs while buildbot records
    the change.
    """
    repository = str(chdict.get("repository") or "")
    return _codebase_by_repository().get(repository, repository)


def projects() -> list[buildbot.process.project.Project]:
    """Return the projects for `c['projects']`.

    A builder whose `project` is not in this list is a configuration
    error. The error names the builder, not the missing project.
    """
    import buildbot.process.project

    from . import clan_destiny

    return [
        buildbot.process.project.Project(
            name=clan_destiny.constants.PROJECT,
            slug=clan_destiny.constants.PROJECT,
            description="The clan-destiny fleet",
        )
    ]


def authz() -> buildbot.www.authz.Authz:
    """Return the `Authz` object, with the rules of each codebase."""
    from . import clan_destiny

    return clan_destiny.authz.initialize()


#: The builders and the schedulers of a codebase.
type Contribution = tuple[
    Iterator[buildbot.config.builder.BuilderConfig],
    Iterator[buildbot.schedulers.base.ReconfigurableBaseScheduler],
]


def initialize() -> Contribution:
    """Return the builders and the schedulers of each codebase.

    Initialize the workers first. A builder that names an unknown worker
    is a configuration error.
    """
    from . import clan_destiny

    return clan_destiny.initialize()


def __getattr__(name: str) -> ModuleType:
    """Import a submodule the first time that a caller names it."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f".{name}", __name__)
    globals()[name] = module
    return module
