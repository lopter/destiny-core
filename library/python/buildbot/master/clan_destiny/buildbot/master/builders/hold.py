# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from buildbot.process import buildrequest
from twisted.internet import defer

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_HOLD as PROPERTY_MASTER_HOLD,
)

# These imports are for the type checker only, because Python 3.14 does
# not evaluate an annotation when it defines a function.
if TYPE_CHECKING:
    import buildbot.data.buildrequests
    import buildbot.master
    import buildbot.process.builder
    import buildbot.process.workerforbuilder  # noqa: TC004


def can_start_build(
    builder: buildbot.process.builder.Builder,
    worker: buildbot.process.workerforbuilder.AbstractWorkerForBuilder,
    request: buildrequest.BuildRequest,
) -> bool:
    return not _held(request.properties.getProperty(PROPERTY_MASTER_HOLD))


@defer.inlineCallbacks
def collapse_requests(
    master: buildbot.master.BuildMaster,
    builder: buildbot.process.builder.Builder | None,
    new: buildbot.data.buildrequests.BuildRequestData,
    old: buildbot.data.buildrequests.BuildRequestData,
) -> Generator[defer.Deferred[Any], Any, bool]:
    new_held, old_held = yield defer.gatherResults(
        [
            _buildset_held(master=master, request=new),
            _buildset_held(master=master, request=old),
        ],
        consumeErrors=True,
    )
    if new_held != old_held:
        return False
    collapsible = yield buildrequest.BuildRequest.canBeCollapsed(
        master, new, old
    )
    return bool(collapsible)


@defer.inlineCallbacks
def _buildset_held(
    *,
    master: buildbot.master.BuildMaster,
    request: buildbot.data.buildrequests.BuildRequestData,
) -> Generator[defer.Deferred[Any], Any, bool]:
    path = ("buildsets", str(request["buildsetid"]), "properties")
    buildset_properties = yield master.data.get(path)
    entry = buildset_properties.get(PROPERTY_MASTER_HOLD)
    return entry is not None and _held(entry[0])


def _held(hold: object) -> bool:
    return hold is not None and hold == master_settings.running_generation()
