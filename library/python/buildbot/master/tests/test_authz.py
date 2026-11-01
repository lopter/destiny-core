# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the authorisation rules of the master.

The tests send each request of a matrix through `Authz.assertUserAllowed`
with a fake master, and compare the decision with the matrix.
"""

import re
from typing import Any

import pytest
import twisted.trial.unittest
from buildbot.test import fakedb
from buildbot.test.fake import fakemaster
from buildbot.test.reactor import TestReactorMixin
from buildbot.www import authz as www_authz
from buildbot.www.authz import endpointmatchers
from twisted.internet import defer
from twisted.python import failure

from clan_destiny.buildbot.master import authz, codebases, config
from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    authz as clan_destiny_authz,
)
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.schedulers import (
    force as clan_destiny_force,
)
from clan_destiny.buildbot.master.schedulers import force

#: The fixture fleet of `tests/data/ownership.json`.
OWNED = "wks-aaa-owned"
OWNER = "owner-a"
OTHER = "nsrv-bbb-owned"
OTHER_OWNER = "owner-b"
SHARED = "nsrv-aaa-shared"

REPOSITORY = "gitolite@git.example.invalid:clan-destiny"
CODEBASE = "clan-destiny"
PROJECT = "clan-destiny"

#: The pipeline builder identifier and the build identifier of each machine.
BUILDERS: dict[str, tuple[int, int]] = {
    OWNED: (77, 13),
    OTHER: (78, 14),
    SHARED: (79, 15),
}

#: The identifiers of the deployment builders and of the evaluation builder.
#: A force request names them by `builderid`.
DEPLOY_BUILDERS: dict[str, int] = {
    OWNED: 87,
    OTHER: 88,
    SHARED: 89,
}
EVAL_BUILDER_ID = 90


def deploy_scheduler(machine: str) -> str:
    """Return the name of the deployment force scheduler of `machine`."""
    return force.name_for(constants.builder_deploy_name(machine))


def eval_scheduler(owner: str) -> str:
    """Return the name of the evaluation force scheduler of `owner`."""
    return clan_destiny_force.owner_eval_scheduler_name(
        builder=constants.BUILDER_EVAL, owner=owner
    )


#: The user who started the builds. This user is not an actor, so the
#: rules for the user who started a build do not apply.
BUILD_STARTER = "someone-else@example.invalid"

ACTORS: dict[str, dict[str, Any]] = {
    "anonymous": {"anonymous": True},
    "visitor": {
        "username": "visitor",
        "email": "visitor@example.invalid",
        "groups": ["buildbot-login"],
    },
    OWNER: {
        "username": OWNER,
        "email": f"{OWNER}@example.invalid",
        "groups": ["buildbot-login"],
    },
    "root": {
        "username": "root",
        "email": "root@example.invalid",
        "groups": ["buildbot-login", "buildbot-admin"],
    },
}

#: The endpoint and the action of each capability. A force request with no
#: options makes buildbot use all the builders of the scheduler.
CAPABILITIES: dict[str, tuple[tuple[str | int, ...], str]] = {
    "read a build": (("builds", BUILDERS[OWNED][1]), "get"),
    "force own evaluation": (
        ("forceschedulers", eval_scheduler(OWNER)),
        "force",
    ),
    # The upstream `ForceBuildEndpointMatcher` checks only the builder. A
    # rule with it for `eval` would also allow this scheduler.
    "force the fleet evaluation": (
        ("forceschedulers", force.name_for(constants.BUILDER_EVAL)),
        "force",
    ),
    "force another owner's evaluation": (
        ("forceschedulers", eval_scheduler(OTHER_OWNER)),
        "force",
    ),
    "force own deployment": (
        ("forceschedulers", deploy_scheduler(OWNED)),
        "force",
    ),
    "force another machine's deployment": (
        ("forceschedulers", deploy_scheduler(OTHER)),
        "force",
    ),
    "force a shared machine's deployment": (
        ("forceschedulers", deploy_scheduler(SHARED)),
        "force",
    ),
    "stop own pipeline": (("builds", BUILDERS[OWNED][1]), "stop"),
    "stop another machine's pipeline": (
        ("builds", BUILDERS[OTHER][1]),
        "stop",
    ),
    "rebuild own pipeline": (
        ("builds", BUILDERS[OWNED][1]),
        "rebuild",
    ),
    "rebuild a shared machine's pipeline": (
        ("builds", BUILDERS[SHARED][1]),
        "rebuild",
    ),
    "enable a scheduler": (("schedulers", 1), "enable"),
}

#: True if the actor has the capability, False if buildbot raises `Forbidden`.
MATRIX: dict[str, dict[str, bool]] = {
    "read a build": {
        "anonymous": False,
        "visitor": True,
        OWNER: True,
        "root": True,
    },
    "force own evaluation": {
        "anonymous": False,
        "visitor": False,
        OWNER: True,
        "root": True,
    },
    "force the fleet evaluation": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "force another owner's evaluation": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "force own deployment": {
        "anonymous": False,
        "visitor": False,
        OWNER: True,
        "root": True,
    },
    "force another machine's deployment": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "force a shared machine's deployment": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "stop own pipeline": {
        "anonymous": False,
        "visitor": False,
        OWNER: True,
        "root": True,
    },
    "stop another machine's pipeline": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "rebuild own pipeline": {
        "anonymous": False,
        "visitor": False,
        OWNER: True,
        "root": True,
    },
    "rebuild a shared machine's pipeline": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
    "enable a scheduler": {
        "anonymous": False,
        "visitor": False,
        OWNER: False,
        "root": True,
    },
}


class TestMatrix(TestReactorMixin, twisted.trial.unittest.TestCase):
    """Tests that send requests through `assertUserAllowed`.

    The case is a trial `TestCase`, because `TestReactorMixin` uses
    `self.patch`.
    """

    DRAIN_STEPS = 64
    DRAIN_SECONDS = 1

    def setUp(self) -> None:
        self.setup_test_reactor()
        self.master = self.drain(fakemaster.make_master(self, wantData=True))
        self.drain(self.master.db.insert_test_data(self._rows()))
        # Use the real configuration, so that the rules and the schedulers
        # are those of the master.
        configuration = config.initialize(master_settings.current())
        self.authz = configuration["www"]["authz"]
        schedulers = list(configuration["schedulers"])
        # The force endpoint gets the scheduler from the master. A fake
        # master has no scheduler manager.
        self.master.allSchedulers = lambda: schedulers
        # A scheduler finds its master through its parent. Setting the
        # attribute, and not `setServiceParent`, starts no service.
        for scheduler in schedulers:
            scheduler.parent = self.master
        self.authz.setMaster(self.master)

    def _rows(self) -> list[Any]:
        rows: list[Any] = [
            fakedb.Master(id=88),
            fakedb.Worker(id=13, name="wrk"),
            fakedb.Buildset(id=8822),
            fakedb.BuildsetProperty(
                buildsetid=8822,
                property_name="owner",
                property_value=f'["{BUILD_STARTER}", "force"]',
            ),
        ]
        rows += [
            fakedb.Builder(
                id=builderid, name=constants.builder_deploy_name(machine)
            )
            for machine, builderid in sorted(DEPLOY_BUILDERS.items())
        ]
        rows.append(
            fakedb.Builder(id=EVAL_BUILDER_ID, name=constants.BUILDER_EVAL)
        )
        for machine, (builderid, buildid) in sorted(BUILDERS.items()):
            rows += [
                fakedb.Builder(
                    id=builderid,
                    name=constants.builder_build_name(machine),
                ),
                fakedb.BuildRequest(
                    id=buildid, buildsetid=8822, builderid=builderid
                ),
                fakedb.Build(
                    id=buildid,
                    builderid=builderid,
                    masterid=88,
                    workerid=13,
                    buildrequestid=buildid,
                    number=buildid,
                ),
            ]
        return rows

    def drain(self, deferred: defer.Deferred[Any]) -> Any:
        """Advance the test clock until `deferred` fires. Return its result."""
        collected: list[Any] = []
        deferred.addBoth(collected.append)
        for _ in range(self.DRAIN_STEPS):
            if collected:
                break
            self.reactor.advance(self.DRAIN_SECONDS)
        if not collected:
            raise AssertionError(
                "a deferred did not fire after "
                f"{self.DRAIN_STEPS} turns of the test clock; it is "
                "waiting on something other than time and these tests "
                "need a trial runner"
            )
        outcome = collected[0]
        if isinstance(outcome, failure.Failure):
            outcome.raiseException()
        return outcome

    def allowed(self, capability: str, actor: str) -> bool:
        endpoint, action = CAPABILITIES[capability]
        try:
            self.drain(
                self.authz.assertUserAllowed(
                    endpoint, action, {}, ACTORS[actor]
                )
            )
        except www_authz.Forbidden:
            return False
        return True

    def test_the_matrix(self) -> None:
        wrong = {
            (capability, actor): expected
            for capability, row in MATRIX.items()
            for actor, expected in row.items()
            if self.allowed(capability, actor) is not expected
        }
        assert not wrong, (
            "these cells did not decide the way the matrix says they "
            f"must (the value shown is the expected one): {wrong}"
        )

    def test_the_matrix_covers_every_actor(self) -> None:
        """Each row of the matrix has a value for each actor."""
        for capability, row in MATRIX.items():
            assert set(row) == set(ACTORS), capability

    def force_allowed(
        self, scheduler: str, builderid: int, actor: str = OWNER
    ) -> bool:
        """Return True if `actor` can force `scheduler` on `builderid`."""
        try:
            self.drain(
                self.authz.assertUserAllowed(
                    ("forceschedulers", scheduler),
                    "force",
                    {"builderid": builderid},
                    ACTORS[actor],
                )
            )
        except www_authz.Forbidden:
            return False
        return True

    def test_a_builderid_reaches_the_builder_of_the_scheduler(
        self,
    ) -> None:
        """A force request can name a builder of its own scheduler."""
        assert self.force_allowed(
            deploy_scheduler(OWNED), DEPLOY_BUILDERS[OWNED]
        )
        assert self.force_allowed(eval_scheduler(OWNER), EVAL_BUILDER_ID)

    def test_a_builderid_cannot_aim_a_scheduler_at_another_builder(
        self,
    ) -> None:
        """A force request cannot name a builder of another scheduler."""
        # buildbot does not check that the `builderid` of a force request
        # is a builder of the scheduler. The builder name of each rule
        # refuses it.
        aimed = {
            "another machine's deployment": (
                deploy_scheduler(OWNED),
                DEPLOY_BUILDERS[OTHER],
            ),
            "a shared machine's deployment": (
                deploy_scheduler(OWNED),
                DEPLOY_BUILDERS[SHARED],
            ),
            "the owner's pipeline": (
                deploy_scheduler(OWNED),
                BUILDERS[OWNED][0],
            ),
            "the owner's deployment, through the evaluation": (
                eval_scheduler(OWNER),
                DEPLOY_BUILDERS[OWNED],
            ),
            "the evaluation, through the deployment": (
                deploy_scheduler(OWNED),
                EVAL_BUILDER_ID,
            ),
        }
        allowed = [
            case
            for case, (scheduler, builderid) in aimed.items()
            if self.force_allowed(scheduler, builderid)
        ]
        assert not allowed, allowed

    def test_an_owner_cannot_force_a_pipeline_through_any_scheduler(
        self,
    ) -> None:
        """No rule lets an owner force a pipeline builder."""
        for machine in (OWNED, OTHER, SHARED):
            endpoint = (
                "forceschedulers",
                force.name_for(constants.builder_build_name(machine)),
            )
            with pytest.raises(www_authz.Forbidden):
                self.drain(
                    self.authz.assertUserAllowed(
                        endpoint, "force", {}, ACTORS[OWNER]
                    )
                )


def test_a_shared_machine_produces_no_owner_rule() -> None:
    """No rule names an owner role for a machine that has no owner."""
    rules = codebases.authz().allowRules
    assert not [
        rule
        for rule in rules
        if clan_destiny_authz.machine_owner_role(SHARED)
        == getattr(rule, "role", None)
    ]


@pytest.mark.parametrize(
    ("scheduler", "builder"),
    [
        ("force-eval-owner-a", ""),
        ("", "eval"),
        ("force-eval-owner-a", "deploy-*"),
        ("force-eval-owner-a", "eval?"),
        ("force-eval-owner-a", "[e]val"),
        ("force-*", "eval"),
    ],
    ids=[
        "no-builder",
        "no-scheduler",
        "builder-star",
        "builder-question-mark",
        "builder-bracket",
        "scheduler-star",
    ],
)
def test_a_force_grant_names_both_exactly(scheduler: str, builder: str) -> None:
    """A force rule must name one scheduler and one builder, with no pattern."""
    with pytest.raises(ValueError, match="must name its"):
        authz.ForceSchedulerEndpointMatcher(
            scheduler=scheduler, builder=builder, role="somebody"
        )


def test_the_rule_list_ends_in_a_refusal() -> None:
    """The rule list ends in a refusal of all requests.

    buildbot allows a request that no rule matches
    (`buildbot/www/authz/authz.py`, `assertUserAllowed`).
    """
    last = codebases.authz().allowRules[-1]
    assert isinstance(last, endpointmatchers.AnyEndpointMatcher)
    assert last.role == authz.ROLE_NOBODY
    assert last.defaultDeny is True


def test_anonymous_read_is_off_unless_asked_for() -> None:
    """The anonymous role gets no rule unless `allow_anonymous_read` is set."""
    closed = authz.allow_rules([])
    assert authz.ROLE_ANONYMOUS not in {
        getattr(rule, "role", None) for rule in closed
    }
    opened = authz.allow_rules([], allow_anonymous_read=True)
    assert authz.ROLE_ANONYMOUS in {
        getattr(rule, "role", None) for rule in opened
    }


def test_every_force_rule_names_a_scheduler_that_exists(
    settings: master_settings.Settings,
) -> None:
    """Each force rule names a scheduler of the configuration."""
    declared = {
        scheduler.name
        for scheduler in config.initialize(settings)["schedulers"]
    }
    for rule in codebases.authz().allowRules:
        named = getattr(rule, "scheduler", None)
        if named is not None:
            assert named in declared, named


@pytest.mark.parametrize(
    ("branch", "accepted"),
    [
        (f"refs/heads/{OWNER}/wip", True),
        (f"refs/heads/{OWNER}/some/deep/branch", True),
        ("refs/heads/wip", False),
        (f"refs/heads/other-{OWNER}/wip", False),
        (f"refs/heads/{OWNER}2/wip", False),
        (f"refs/heads/{OWNER}/" + "a" * 101, False),
        (f"refs/heads/{OWNER}/wip\n", False),
        (f"refs/heads/{OWNER}/wip\nrefs/heads/wip", False),
        (f"{OWNER}/wip", False),
        (f"refs/tags/{OWNER}/wip", False),
    ],
    ids=[
        "own-prefix",
        "own-prefix-nested",
        "shared-branch",
        "prefix-extended-on-the-left",
        "prefix-extended-on-the-right",
        "too-long",
        "trailing-newline",
        "newline-then-the-shared-branch",
        "short-name",
        "tag-under-the-own-prefix",
    ],
)
def test_the_branch_pattern_pins_the_owner(branch: str, accepted: bool) -> None:
    r"""The branch pattern accepts only the branches of the owner.

    The pattern must end in `\Z`, because buildbot uses `re.match`, and
    `$` also matches before a trailing newline.
    """
    pattern = re.compile(clan_destiny_force.owner_branch_pattern(OWNER))
    assert (pattern.match(branch) is not None) is accepted


def test_the_admin_force_scheduler_needs_a_branch_to_offer() -> None:
    """The admin force scheduler refuses an empty list of branches."""
    with pytest.raises(ValueError, match="at least one branch"):
        force.admin_force_scheduler(
            builder="eval",
            branches=[],
            repository=REPOSITORY,
            codebase=CODEBASE,
            project=PROJECT,
        )
