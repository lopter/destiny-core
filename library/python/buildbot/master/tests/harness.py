# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A test case for buildbot steps that runs under pytest.

This module imports buildbot, so it is not part of `fixtures`. The case
is a trial `TestCase`, because `TestReactorMixin` uses `self.patch`.
"""

from typing import Any

import twisted.trial.unittest
from buildbot.test.reactor import TestReactorMixin
from buildbot.test.steps import TestBuildStepMixin
from twisted.internet import defer
from twisted.python import failure


class StepTestCase(
    TestBuildStepMixin, TestReactorMixin, twisted.trial.unittest.TestCase
):
    """A step test case that runs without a trial runner.

    The test reactor is a clock, and all the parts of the harness are
    fakes. Thus a pending deferred waits only for time.
    """

    #: The limits of `drain`: turns, and virtual seconds for each turn.
    DRAIN_STEPS = 64
    DRAIN_SECONDS = 1

    def setUp(self) -> None:
        self.setup_test_reactor()
        self.drain(self.setup_test_build_step())

    def drain(self, deferred: defer.Deferred[Any]) -> Any:
        """Advance the test clock until `deferred` fires.

        Returns:
            The result of `deferred`.

        Raises:
            AssertionError: The deferred did not fire in `DRAIN_STEPS`
                turns of the clock.
            Exception: The exception of a deferred that failed.
        """
        collected: list[Any] = []
        deferred.addBoth(collected.append)
        for _ in range(self.DRAIN_STEPS):
            if collected:
                break
            self.reactor.advance(self.DRAIN_SECONDS)
        if not collected:
            raise AssertionError(
                "the harness returned a deferred that did not fire after "
                f"{self.DRAIN_STEPS} turns of the test clock; it is waiting "
                "on something other than time and these tests need a trial "
                "runner"
            )
        outcome = collected[0]
        if isinstance(outcome, failure.Failure):
            outcome.raiseException()
        return outcome
