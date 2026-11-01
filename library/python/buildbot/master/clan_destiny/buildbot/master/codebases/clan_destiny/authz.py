# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The authorisation rules for the owners of the machines.

The rules come from the ownership table, thus each machine with an owner
gets its rules. A machine without an owner gets no rule here: an
administrator, or the owner of a build, controls its builders.
"""

from collections.abc import Mapping, Sequence

import buildbot.www.authz
from buildbot.www.authz import endpointmatchers, roles

from clan_destiny.buildbot import master
from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    schedulers,
    tables,
)


def initialize() -> buildbot.www.authz.Authz:
    """Return the `Authz` object with the rules of this codebase."""
    by_owner = tables.Ownership.machines_by_owner()
    rules: list[endpointmatchers.EndpointMatcherBase] = []
    for owner, machines in sorted(by_owner.items()):
        eval_scheduler = schedulers.force.owner_eval_scheduler_name(
            builder=constants.BUILDER_EVAL, owner=owner
        )
        for machine in machines:
            rules += owner_rules(machine=machine, eval_scheduler=eval_scheduler)
    return master.authz.make_authz(
        rules=master.authz.allow_rules(
            rules, master_settings.current().web.allow_anonymous_read
        ),
        role_matchers=[RolesFromMachineOwner(by_owner)],
    )


def owner_rules(
    *, machine: str, eval_scheduler: str
) -> list[endpointmatchers.EndpointMatcherBase]:
    """Return the rules that the owner of a machine gets.

    The owner can force the evaluation builder through `eval_scheduler`,
    and the deployment of the machine through its own scheduler. Each
    force rule names the scheduler, because the branch of the scheduler
    selects the signing policy. The owner can also stop and rebuild the
    builds of the machine. The owner cannot stop or rebuild an
    evaluation, because an evaluation builds the whole fleet.

    Args:
        machine: The name of the machine.
        eval_scheduler: The evaluation force scheduler of the owner.
    """
    role = machine_owner_role(machine)
    deploy_builder = constants.builder_deploy_name(machine)
    build_builder = constants.builder_build_name(machine)
    # With `defaultDeny=True`, buildbot refuses a request that matches the
    # endpoint but not the role, and it does not try the next rules
    # (`buildbot/www/authz/authz.py:105`).
    rules: list[endpointmatchers.EndpointMatcherBase] = [
        master.authz.ForceSchedulerEndpointMatcher(
            scheduler=eval_scheduler,
            builder=constants.BUILDER_EVAL,
            role=role,
            defaultDeny=False,
        ),
        master.authz.ForceSchedulerEndpointMatcher(
            scheduler=master.schedulers.force.name_for(deploy_builder),
            builder=deploy_builder,
            role=role,
            defaultDeny=False,
        ),
    ]
    for builder in (deploy_builder, build_builder):
        rules += [
            endpointmatchers.StopBuildEndpointMatcher(
                builder=builder, role=role, defaultDeny=False
            ),
            endpointmatchers.RebuildBuildEndpointMatcher(
                builder=builder, role=role, defaultDeny=False
            ),
        ]
    return rules


def machine_owner_role(machine: str) -> str:
    return f"machine-owner-{machine}"


class RolesFromMachineOwner(roles.RolesFromBase):
    """Give the role `machine-owner-<machine>` to the owner of a machine.

    The role does not come from a POSIX group, because the group names
    are longer than the 31 characters that nixpkgs accepts
    (`nixos/modules/config/users-groups.nix:212`).

    Do not make this a subclass of `RolesFromOwner`. `Authz.__init__`
    calls such a matcher with different arguments.

    Args:
        machines_by_owner: The machines of each owner login.
    """

    def __init__(self, machines_by_owner: Mapping[str, Sequence[str]]) -> None:
        super().__init__()
        self._machines = {
            owner: tuple(machines)
            for owner, machines in machines_by_owner.items()
        }

    def getRolesFromUser(self, userDetails: Mapping[str, object]) -> list[str]:
        username = userDetails.get("username")
        if not isinstance(username, str):
            return []
        return [
            machine_owner_role(machine)
            for machine in self._machines.get(username, ())
        ]
