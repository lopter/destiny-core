# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The builders of this codebase."""

from collections.abc import Iterator

import buildbot.config.builder

from clan_destiny.buildbot import master
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    factories,
    tables,
)


def initialize() -> Iterator[buildbot.config.builder.BuilderConfig]:
    """Return the builders of this codebase.

    - One evaluation builder for the whole fleet, on the build host.
      Evaluation cannot be offloaded to a remote builder.
    - One pipeline builder for each machine that the clan builds, on the
      build host. The outputs stay on the host that built them.
    - One deployment builder for each machine that the clan builds, on
      the master-local worker. The key that can activate a system is not
      on the build host.
    - The builder that shows the attributes that did not evaluate.

    The authorisation rules select builders by name, thus each machine
    has its own builders. buildbot matches a builder name with `fnmatch`,
    thus a name must not contain a glob character.

    A build request for a builder without a connected worker stays in
    the queue, and nothing cancels it. The master-local worker is always
    connected, thus a deployment always starts. The deployment then finds
    out if the target machine is on.
    """
    yield buildbot.config.builder.BuilderConfig(
        name=constants.BUILDER_EVAL,
        workernames=[master.workers.build_worker()],
        project=constants.PROJECT,
        factory=factories.eval.initialize(
            failed_scheduler=constants.SCHEDULER_EVAL_FAILED,
            trigger_prefix=constants.SCHEDULER_TRIGGER_BUILD_PREFIX,
            codebase=constants.CODEBASE,
        ),
        canStartBuild=master.builders.hold.can_start_build,
        collapseRequests=master.builders.hold.collapse_requests,
        tags=["eval"],
    )
    for machine, entry in tables.Ownership.built():
        yield buildbot.config.builder.BuilderConfig(
            name=constants.builder_build_name(machine),
            workernames=[master.workers.build_worker()],
            project=constants.PROJECT,
            factory=factories.machine.initialize(
                machine=machine,
                entry=entry,
                deploy_scheduler=(
                    constants.scheduler_trigger_deploy_name(machine)
                ),
            ),
            tags=["build", machine, entry.zone_name],
        )
    for machine, entry in tables.Ownership.built():
        yield buildbot.config.builder.BuilderConfig(
            name=constants.builder_deploy_name(machine),
            workernames=[master.workers.local_worker()],
            project=constants.PROJECT,
            factory=factories.deploy.initialize(
                machine=machine, target=entry.target
            ),
            # Only one deployment of a machine runs at a time, from a
            # pipeline or from a force button.
            locks=[factories.deploy.machine_lock(machine).access("exclusive")],
            tags=["deploy", machine, entry.zone_name],
        )
    yield from master.builders.dummy.initialize(
        name=constants.BUILDER_EVAL_FAILED,
        worker=master.workers.local_worker(),
        project=constants.PROJECT,
    )
