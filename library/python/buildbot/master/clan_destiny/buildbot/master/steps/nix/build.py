# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Steps that build the closure of one machine and remove its out-links."""

from collections.abc import Generator
from typing import Any

from buildbot import interfaces
from buildbot.process import buildstep, results
from twisted.internet import defer

from clan_destiny.buildbot.master.steps import utils as steps_utils


class Build(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Build the closure of one machine from its `drvPath`, and root it.

    The step also runs when the closure is already in the cache. Until
    the copy, the out-link is the only garbage collector root of the
    closure on the build host.

    Args:
        drv_path: The derivation of the machine.
        out_link: The path of the out-link.
    """

    name = "nix-build"
    # The steps that follow cannot sign or copy a closure that does not exist.
    haltOnFailure = True
    # No `maxTime`: a closure build can take hours. The silence timeout
    # stops a build that hangs, and the loss of the worker connection
    # stops a build on a host that is gone.
    renderables = ("drv_path", "out_link")

    def __init__(
        self,
        drv_path: interfaces.IMaybeRenderableType[str],
        out_link: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.drv_path = steps_utils.rendered(drv_path)
        self.out_link = steps_utils.rendered(out_link)
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        cmd = yield self.makeRemoteShellCommand(
            command=[
                "nix",
                "build",
                "-L",
                "--option",
                "keep-going",
                "true",
                "--out-link",
                self.out_link,
                f"{self.drv_path}^*",
            ]
        )
        yield self.runCommand(cmd)
        result: int = cmd.results()
        return result


class DropOutLinks(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Remove the out-links of the build after the copy.

    The step runs also after a failure. Otherwise, the out-links of the
    failed builds stay on the build host and keep their closures.

    Args:
        out_link_dir: The directory that contains the out-links.
    """

    name = "nix-drop-out-links"
    description = "dropping out-links"
    descriptionDone = "out-links dropped"
    alwaysRun = True
    renderables = ("out_link_dir",)

    def __init__(
        self, out_link_dir: interfaces.IMaybeRenderableType[str], **kwargs: Any
    ) -> None:
        self.out_link_dir = steps_utils.rendered(out_link_dir)
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        cmd = yield self.makeRemoteShellCommand(
            command=["rm", "-rf", "--", self.out_link_dir]
        )
        yield self.runCommand(cmd)
        if cmd.didFail():
            # The closure is already on the receiver. A link that stays
            # only uses disk space.
            return results.WARNINGS
        return results.SUCCESS
