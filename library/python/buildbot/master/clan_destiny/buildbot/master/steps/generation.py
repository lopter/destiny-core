# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from collections.abc import Generator
from typing import Any

from buildbot.process import buildstep, properties, results
from twisted.internet import defer
from twisted.python import log

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_HOLD as PROPERTY_MASTER_HOLD,
)


class Reevaluate(buildstep.BuildStep):
    name = "master-reevaluate"
    description = "comparing generations"
    descriptionDone = "generation current"

    def __init__(
        self,
        *,
        scheduler: str,
        codebase: str,
        **kwargs: Any,
    ) -> None:
        self.scheduler = scheduler
        self.codebase = codebase
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        try:
            installed = master_settings.read_installed_generation()
        except master_settings.Error as ex:
            reason = str(ex)
            yield self._report_failure(
                reason=reason, summary="no installed generation"
            )
            raise buildstep.BuildStepFailed(reason) from ex
        evaluated = self.getProperty(PROPERTY_MASTER_EVALUATING_GENERATION)
        if evaluated is None:
            self.descriptionDone = "the run has no generation"
            return results.SKIPPED
        if evaluated == installed:
            return results.SUCCESS
        branch = str(self.getProperty("branch"))
        try:
            yield self._trigger(branch=branch, hold=evaluated)
        except Exception as ex:
            log.err(ex, f"the evaluation of {branch} could not be scheduled")
            reason = (
                f"the evaluation of {branch!r} could not be scheduled on "
                f"{self.scheduler}: {ex}. Force the evaluation of that "
                "reference"
            )
            yield self._report_failure(
                reason=reason, summary="evaluation not scheduled"
            )
            raise buildstep.BuildStepFailed(reason) from ex
        yield self.addCompleteLog(
            "generation",
            f"The master generation {evaluated} evaluated this run, and "
            f"the host of the master has {installed}. The evaluation of "
            f"{branch} does not start while the master runs {evaluated}.",
        )
        self.descriptionDone = f"evaluation of {branch} requested"
        return results.SUCCESS

    @defer.inlineCallbacks
    def _report_failure(
        self, *, reason: str, summary: str
    ) -> Generator[defer.Deferred[Any], Any, None]:
        # buildbot discards the message of a `BuildStepFailed`, and this
        # step has no command log.
        yield self.addCompleteLog("generation", reason)
        self.descriptionDone = summary

    @defer.inlineCallbacks
    def _trigger(
        self, *, branch: str, hold: str
    ) -> Generator[defer.Deferred[Any], Any, None]:
        assert self.master is not None
        assert self.build is not None
        scheduler = self.master.scheduler_manager.namedServices[self.scheduler]
        props = properties.Properties()
        props.setProperty(PROPERTY_MASTER_HOLD, hold, self.name)
        ids_deferred: defer.Deferred[Any]
        result_deferred: defer.Deferred[Any]
        ids_deferred, result_deferred = scheduler.trigger(
            waited_for=False,
            # The evaluator resolves the reference, so the revision is the
            # head of the reference when the evaluation starts.
            sourcestamps=[
                {
                    "codebase": self.codebase,
                    "branch": branch,
                    "revision": None,
                    "repository": self.getProperty("repository", ""),
                    "project": self.getProperty("project", ""),
                }
            ],
            set_props=props,
            parent_buildid=self.build.buildid,
            parent_relationship="Triggered from",
        )
        # It fails only when the scheduler stops before the evaluation ends.
        result_deferred.addErrback(lambda _: None)
        yield ids_deferred
