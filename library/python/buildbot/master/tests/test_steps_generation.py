# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import re
import types
from typing import Any

from buildbot.process import results
from dobles import InstanceDouble, expect  # type: ignore[import-untyped]
from twisted.internet import defer

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_HOLD as PROPERTY_MASTER_HOLD,
)
from clan_destiny.buildbot.master.steps import generation as steps_generation

from . import harness

SCHEDULER = "trigger-eval"
CODEBASE = "clan-destiny"
BRANCH = "refs/heads/wip"
EVALUATED = f"/nix/store/{'a' * 32}-clan-destiny-buildbot-master.json"
INSTALLED = f"/nix/store/{'b' * 32}-clan-destiny-buildbot-master.json"


class TestReevaluate(harness.StepTestCase):
    def setup_reevaluate(
        self,
        *,
        evaluated: str | None,
        installed: str | Exception,
        triggered: bool,
        buildset_error: bool = False,
    ) -> None:
        self.setup_step(
            steps_generation.Reevaluate(
                scheduler=SCHEDULER,
                codebase=CODEBASE,
            )
        )
        assert self.build is not None
        self.build.setProperty("branch", BRANCH, "Build")
        if evaluated is not None:
            self.build.setProperty(
                PROPERTY_MASTER_EVALUATING_GENERATION, evaluated, "Trigger"
            )
        read = expect(master_settings).read_installed_generation.with_args()
        if isinstance(installed, Exception):
            read.and_raise(installed).once()
        else:
            read.and_return(installed).once()
        self.calls: list[dict[str, Any]] = []
        scheduler = InstanceDouble(
            "buildbot.schedulers.triggerable.Triggerable"
        )
        trigger = expect(scheduler).trigger.and_return_result_of(
            lambda **kwargs: self._trigger(buildset_error, **kwargs)
        )
        if triggered:
            trigger.once()
        else:
            trigger.never()
        self.master.scheduler_manager = types.SimpleNamespace(
            namedServices={SCHEDULER: scheduler}
        )
        self.expect_commands()

    def _trigger(
        self, buildset_error: bool, **kwargs: Any
    ) -> tuple[defer.Deferred[Any], defer.Deferred[Any]]:
        self.calls.append(kwargs)
        if buildset_error:
            return defer.fail(RuntimeError("no buildset")), defer.Deferred()
        return defer.succeed((1, {11: 21})), defer.Deferred()

    def test_a_run_of_the_installed_generation_triggers_nothing(
        self,
    ) -> None:
        self.setup_reevaluate(
            evaluated=INSTALLED, installed=INSTALLED, triggered=False
        )
        self.expect_outcome(
            result=results.SUCCESS, state_string="generation current"
        )
        self.drain(self.run_step())

    def test_a_run_of_another_generation_is_evaluated_again(self) -> None:
        self.setup_reevaluate(
            evaluated=EVALUATED, installed=INSTALLED, triggered=True
        )
        self.expect_outcome(
            result=results.SUCCESS,
            state_string=f"evaluation of {BRANCH} requested",
        )
        self.expect_log_file(
            "generation", re.compile(f".*{EVALUATED}.*{INSTALLED}")
        )
        self.drain(self.run_step())
        (call,) = self.calls
        assert call["waited_for"] is False
        (sourcestamp,) = call["sourcestamps"]
        assert sourcestamp["branch"] == BRANCH
        assert sourcestamp["codebase"] == CODEBASE
        assert sourcestamp["revision"] is None
        hold = call["set_props"].getProperty(PROPERTY_MASTER_HOLD)
        assert hold == EVALUATED

    def test_a_run_without_a_generation_triggers_nothing(self) -> None:
        self.setup_reevaluate(
            evaluated=None, installed=INSTALLED, triggered=False
        )
        self.expect_outcome(
            result=results.SKIPPED,
            state_string="the run has no generation (skipped)",
        )
        self.drain(self.run_step())

    def test_an_unknown_installed_generation_fails_the_step(self) -> None:
        reason = "the installed generation cannot be read"
        self.setup_reevaluate(
            evaluated=EVALUATED,
            installed=master_settings.Error(reason),
            triggered=False,
        )
        self.expect_outcome(
            result=results.FAILURE,
            state_string="no installed generation (failure)",
        )
        self.expect_log_file("generation", reason)
        self.drain(self.run_step())

    def test_a_buildset_that_cannot_be_created_fails_the_step(self) -> None:
        self.setup_reevaluate(
            evaluated=EVALUATED,
            installed=INSTALLED,
            triggered=True,
            buildset_error=True,
        )
        self.expect_outcome(
            result=results.FAILURE,
            state_string="evaluation not scheduled (failure)",
        )
        self.expect_log_file(
            "generation", re.compile(f".*{re.escape(BRANCH)}.*Force")
        )
        self.drain(self.run_step())
        self.flushLoggedErrors(RuntimeError)
