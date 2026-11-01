# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The builder that shows an attribute that failed to evaluate.

nix-eval-jobs exits with 0 when an attribute fails. Thus, each failed
attribute becomes a build on this builder, and the build fails with the
evaluation error. The builder runs on the worker of the master, because
the build host can be the broken component.
"""

import buildbot.config.builder
from buildbot.process import factory, properties

from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_ATTR as PROPERTY_NIX_ATTR,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_ERROR as PROPERTY_NIX_ERROR,
)
from clan_destiny.buildbot.master.steps import nix as steps_nix


def initialize(
    *, name: str, worker: str, project: str
) -> list[buildbot.config.builder.BuilderConfig]:
    """Return the builder that fails with an evaluation error.

    Args:
        name: The name of the builder.
        worker: The name of the worker that runs the builder.
        project: The buildbot project of the builder.
    """
    build = factory.BuildFactory()
    build.addStep(
        steps_nix.EvalFailed(
            attr=properties.Property(PROPERTY_NIX_ATTR),
            error=properties.Property(PROPERTY_NIX_ERROR),
        )
    )
    return [
        buildbot.config.builder.BuilderConfig(
            name=name,
            workernames=[worker],
            project=project,
            factory=build,
            tags=["eval"],
        )
    ]
