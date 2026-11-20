# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The names of this codebase, and of its builders and schedulers.

This module imports nothing from this package. Thus each module of the
package can import it without an import cycle.
"""

from clan_destiny.buildbot.master.constants.clan import (
    BUILDER_BUILD_PREFIX as BUILDER_CLAN_BUILD_PREFIX,
)
from clan_destiny.buildbot.master.constants.clan import (
    BUILDER_DEPLOY_PREFIX as BUILDER_CLAN_DEPLOY_PREFIX,
)
from clan_destiny.buildbot.master.constants.clan import (
    SCHEDULER_TRIGGER_PREFIX as SCHEDULER_CLAN_TRIGGER_PREFIX,
)

#: The key of this codebase in the master settings. Nix writes it as
#: `codebases."clan-destiny"`.
NAME = "clan-destiny"

#: The buildbot codebase of the changes, schedulers and source stamps.
#: It is not the empty string, because buildbot uses the empty string
#: when a caller does not give a codebase (`schedulers/base.py:45`,
#: `forcesched.py:818`, `properties.py:99`). Thus a call that forgets
#: the codebase fails.
CODEBASE = "clan-destiny"

#: The buildbot project of the builders and the changes.
PROJECT = "clan-destiny"

#: The evaluation builder of the whole fleet.
BUILDER_EVAL = "eval"

#: The builder that shows an attribute that did not evaluate.
BUILDER_EVAL_FAILED = "eval-failed"

SCHEDULER_PUSH = "push"
SCHEDULER_EVAL_FAILED = f"{SCHEDULER_CLAN_TRIGGER_PREFIX}{BUILDER_EVAL_FAILED}"
SCHEDULER_TRIGGER_EVAL = f"{SCHEDULER_CLAN_TRIGGER_PREFIX}{BUILDER_EVAL}"

#: The prefix of the pipeline scheduler names. The evaluation step adds
#: the machine name to it, as `scheduler_trigger_build_name` does.
SCHEDULER_TRIGGER_BUILD_PREFIX = (
    f"{SCHEDULER_CLAN_TRIGGER_PREFIX}{BUILDER_CLAN_BUILD_PREFIX}"
)

#: The prefix of the branches. The master always uses full reference
#: names, thus do not add or remove this prefix on a received value.
_HEADS = "refs/heads/"
_SHARED_NAME = "wip"

#: The shared branch, which the administrator policy accepts. Each owner
#: has a branch with the same name under the prefix of the owner.
SHARED_BRANCH = f"{_HEADS}{_SHARED_NAME}"


def owner_prefix(owner: str) -> str:
    """Return the reference prefix that an owner can push to."""
    return f"{_HEADS}{owner}/"


def owner_shared_branch(owner: str) -> str:
    """Return the branch of an owner that matches the shared branch."""
    return f"{owner_prefix(owner)}{_SHARED_NAME}"


def builder_build_name(machine: str) -> str:
    """Return the name of the builder that builds a machine."""
    return f"{BUILDER_CLAN_BUILD_PREFIX}{machine}"


def builder_deploy_name(machine: str) -> str:
    """Return the name of the builder that deploys a machine."""
    return f"{BUILDER_CLAN_DEPLOY_PREFIX}{machine}"


def scheduler_trigger_build_name(machine: str) -> str:
    """Return the name of the scheduler that builds a machine."""
    return f"{SCHEDULER_TRIGGER_BUILD_PREFIX}{machine}"


def scheduler_trigger_deploy_name(machine: str) -> str:
    """Return the name of the scheduler that deploys a machine."""
    return f"{SCHEDULER_CLAN_TRIGGER_PREFIX}{builder_deploy_name(machine)}"
