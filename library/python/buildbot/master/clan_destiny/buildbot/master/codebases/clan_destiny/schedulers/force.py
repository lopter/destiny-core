# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The force schedulers of this codebase.

An administrator gets a scheduler for the evaluation of the fleet, and
one for the deployment of each shared machine. Each owner gets a
scheduler for the evaluation from a branch of the owner, and one for
the deployment of each machine of the owner. The pipeline builders have
no force scheduler, because they need the outputs of an evaluation.

The branch selects the signing policy, thus the branch parameter of an
owner accepts only the prefix of that owner. The authorisation rule
names the scheduler of the owner (`authz.py`). The signer also refuses a
reference that is not in its policy.
"""

import re
from collections.abc import Iterator

import buildbot.schedulers.base
from buildbot.schedulers import forcesched

from clan_destiny.buildbot import master
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    settings,
    tables,
)


def initialize() -> Iterator[
    buildbot.schedulers.base.ReconfigurableBaseScheduler
]:
    """Yield the force schedulers of this codebase."""
    yield master.schedulers.force.admin_force_scheduler(
        builder=constants.BUILDER_EVAL,
        branches=branches_of(),
        repository=settings.current().repository,
        codebase=constants.CODEBASE,
        project=constants.PROJECT,
    )
    for owner in sorted(tables.Ownership.machines_by_owner()):
        # All these schedulers use the same evaluation builder. The
        # branch parameter of each one accepts only one owner.
        yield forcesched.ForceScheduler(
            name=owner_eval_scheduler_name(
                builder=constants.BUILDER_EVAL, owner=owner
            ),
            buttonName=f"Evaluate {constants.owner_prefix(owner)}*",
            builderNames=[constants.BUILDER_EVAL],
            codebases=[_codebase_parameter(owner=owner)],
        )
    for machine, entry in tables.Ownership.built():
        builder = constants.builder_deploy_name(machine)
        if entry.owner is None:
            # Without this scheduler, an administrator must force the
            # fleet evaluation to deploy a shared machine that was off.
            # That deploys all the other machines again.
            yield master.schedulers.force.admin_force_scheduler(
                builder=builder,
                branches=branches_of(),
                repository=settings.current().repository,
                codebase=constants.CODEBASE,
                project=constants.PROJECT,
            )
        else:
            # A forced deployment uses the last pipeline build of the
            # machine on the branch (`factories/deploy.py`). Thus the
            # owner can name only a branch of the owner.
            yield forcesched.ForceScheduler(
                name=master.schedulers.force.name_for(builder),
                buttonName=f"Deploy {machine}",
                builderNames=[builder],
                codebases=[_codebase_parameter(owner=entry.owner)],
            )


def _codebase_parameter(*, owner: str) -> forcesched.CodebaseParameter:
    """Return the codebase parameter of the schedulers of an owner.

    The parameter has no revision field, because the evaluator and the
    signer resolve the reference themselves.
    """
    return forcesched.CodebaseParameter(
        codebase=constants.CODEBASE,
        project=constants.PROJECT,
        # buildbot makes a string into a `FixedParameter`, which ignores
        # the submitted value (`buildbot/schedulers/forcesched.py:627-630`).
        repository=settings.current().repository,
        revision=None,
        branch=forcesched.StringParameter(
            name="branch",
            label="Branch:",
            regex=owner_branch_pattern(owner),
            default=constants.owner_shared_branch(owner),
            required=True,
            # The longest reference name that the signer and the
            # evaluator accept: `refs/heads/` and 200 characters.
            maxsize=211,
        ),
    )


def owner_eval_scheduler_name(*, builder: str, owner: str) -> str:
    """Return the name of the evaluation scheduler of an owner.

    `authz.py` also uses this name.
    """
    return f"{master.schedulers.force.name_for(builder)}-{owner}"


def owner_branch_pattern(owner: str) -> str:
    r"""Return the pattern of the branches that an owner can name.

    The pattern agrees with the gitolite refex of the owner, and matches
    a full reference name.

    The pattern ends with `\Z`, not `$`. buildbot uses `regex.match`,
    not `fullmatch` (`buildbot/schedulers/forcesched.py:188-192`). A `$`
    also matches before a final newline, thus it accepts
    `refs/heads/<owner>/wip\n`.
    """
    prefix = re.escape(constants.owner_prefix(owner))
    return rf"^{prefix}[A-Za-z0-9._/-]{{1,100}}\Z"


def branches_of() -> list[str]:
    """Return the branches of the fleet scheduler, the shared one first.

    The list comes from the ownership table. The parameter is strict,
    thus it accepts only these branches.
    """
    owners = sorted(tables.Ownership.machines_by_owner())
    return [
        constants.SHARED_BRANCH,
        *(constants.owner_shared_branch(owner) for owner in owners),
    ]
