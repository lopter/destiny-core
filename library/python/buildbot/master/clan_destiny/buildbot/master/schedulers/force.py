# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Force schedulers.

Each force scheduler must have exactly one builder. If a force request
gives no builder, buildbot builds all builders of the scheduler.
`ForceBuildEndpointMatcher` allows the request if the user can force one
of them.

Import from `buildbot.schedulers.forcesched`, not from `buildbot.plugins`.
`ForceScheduler` is not in `buildbot.plugins.util`, but
`util.ForceScheduler` fails only when buildbot loads the configuration,
with `Unknown component name`.
"""

from collections.abc import Sequence

from buildbot.schedulers import forcesched

#: The prefix of all force scheduler names. `master/authz.py` uses it.
NAME_PREFIX = "force-"


def name_for(builder: str) -> str:
    """Return the name of the force scheduler for `builder`."""
    return f"{NAME_PREFIX}{builder}"


def admin_force_scheduler(
    *,
    builder: str,
    branches: Sequence[str],
    repository: str,
    codebase: str,
    project: str,
) -> forcesched.ForceScheduler:
    """Return the force scheduler for `builder`, for administrators.

    `CodebaseParameter` changes each plain string into a `FixedParameter`,
    which ignores the value that the caller sends
    (`buildbot/schedulers/forcesched.py:627`). The branch must be one of
    `branches`.

    Raises:
        ValueError: `branches` is empty.
    """
    if not branches:
        raise ValueError(
            f"the force scheduler for {builder} needs at least one branch "
            "to offer"
        )
    return forcesched.ForceScheduler(
        name=name_for(builder),
        buttonName=f"Start {builder}",
        builderNames=[builder],
        codebases=[
            forcesched.CodebaseParameter(
                codebase=codebase,
                project=project,
                repository=repository,
                revision=None,
                branch=forcesched.ChoiceStringParameter(
                    name="branch",
                    label="Branch:",
                    choices=list(branches),
                    default=branches[0],
                    # The server refuses other values.
                    strict=True,
                ),
            )
        ],
    )
