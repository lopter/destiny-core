# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Roles, matchers and rules of the web authorisation, for all codebases.

A request that matches no rule is allowed: `Authz.assertUserAllowed`
ends with `return None`. Thus, the rule list ends with a rule that
matches all endpoints and no role. buildbot gives no roles to an
anonymous session, so `RolesFromAnonymous` gives it one.

Each codebase supplies the rules that name its builders.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import buildbot.www.authz
from buildbot.www.authz import endpointmatchers, roles
from twisted.internet import defer

ROLE_ADMIN = "admin"
#: The role of the `buildbot-login` group. This group is also the PAM
#: allowlist, so all users of the web interface have this role.
ROLE_LOGIN = "login"
ROLE_ANONYMOUS = "anonymous"
ROLE_BUILD_OWNER = "build-owner"
#: A role that no user has. The last rule uses it to deny the request.
ROLE_NOBODY = "no-such-role"

#: The characters that make a name an `fnmatch` pattern.
GLOB_CHARACTERS = frozenset("*?[")


class RolesFromAnonymous(roles.RolesFromBase):
    """Give the anonymous role to an unauthenticated session."""

    def getRolesFromUser(self, userDetails: Mapping[str, object]) -> list[str]:
        return [ROLE_ANONYMOUS] if userDetails.get("anonymous") else []


class ForceSchedulerEndpointMatcher(endpointmatchers.ForceBuildEndpointMatcher):
    """A force rule for one scheduler and one builder.

    `ForceBuildEndpointMatcher` checks only the builder, and ignores the
    scheduler name (`buildbot/www/authz/endpointmatchers.py:175`). This
    subclass also checks the scheduler. The builder check is also
    necessary: buildbot does not check that the `builderid` of a request
    is a builder of the scheduler.

    Args:
        scheduler: The exact name of the scheduler.
        builder: The exact name of the builder.
        **kwargs: The other arguments of `ForceBuildEndpointMatcher`.

    Raises:
        ValueError: A name is empty, or contains an `fnmatch` character.
            `self.authz.match` uses `fnmatch`, so a pattern can match
            more than one name.
    """

    def __init__(self, *, scheduler: str, builder: str, **kwargs: Any) -> None:
        for kind, name in (("scheduler", scheduler), ("builder", builder)):
            if not name:
                raise ValueError(
                    f"a force grant must name its {kind} exactly, and got "
                    f"{name!r}: a grant without one matches every {kind}"
                )
            if any(char in name for char in GLOB_CHARACTERS):
                raise ValueError(
                    f"a force grant must name its {kind} exactly, and "
                    f"{name!r} is a pattern: it would grant every {kind} "
                    "it matches"
                )
        self.scheduler = scheduler
        super().__init__(builder=builder, **kwargs)

    def match_ForceSchedulerEndpoint_force(
        self,
        epobject: Any,
        epdict: dict[str, Any],
        options: dict[str, Any],
    ) -> defer.Deferred[Any]:
        if not self.authz.match(str(epdict["schedulername"]), self.scheduler):
            return defer.succeed(None)
        return super().match_ForceSchedulerEndpoint_force(
            epobject, epdict, options
        )


def allow_rules(
    codebase_rules: Iterable[endpointmatchers.EndpointMatcherBase],
    allow_anonymous_read: bool = False,
) -> list[endpointmatchers.EndpointMatcherBase]:
    """Return the rules of a codebase, followed by the common rules.

    The first rule that matches the endpoint and a role of the user
    decides. The last rule denies all requests.

    Args:
        codebase_rules: The rules that name the builders of a codebase.
        allow_anonymous_read: If True, an anonymous session can read.
    """
    rules: list[endpointmatchers.EndpointMatcherBase] = list(codebase_rules)
    rules += [
        # The owner of a build can stop or rebuild it.
        endpointmatchers.StopBuildEndpointMatcher(
            role=ROLE_BUILD_OWNER, defaultDeny=False
        ),
        endpointmatchers.RebuildBuildEndpointMatcher(
            role=ROLE_BUILD_OWNER, defaultDeny=False
        ),
        endpointmatchers.AnyEndpointMatcher(role=ROLE_ADMIN, defaultDeny=False),
        # Only administrators can use the other control endpoints. The
        # matcher for scheduler enable and disable ignores the builder.
        endpointmatchers.AnyControlEndpointMatcher(role=ROLE_ADMIN),
        endpointmatchers.AnyEndpointMatcher(role=ROLE_LOGIN, defaultDeny=False),
    ]
    if allow_anonymous_read:
        rules.append(
            endpointmatchers.AnyEndpointMatcher(
                role=ROLE_ANONYMOUS, defaultDeny=False
            )
        )
    # Without this rule, buildbot allows a request that no rule matches.
    rules.append(endpointmatchers.AnyEndpointMatcher(role=ROLE_NOBODY))
    return rules


def make_authz(
    *,
    rules: Sequence[endpointmatchers.EndpointMatcherBase],
    role_matchers: Sequence[roles.RolesFromBase] = (),
    group_prefix: str = "buildbot-",
) -> buildbot.www.authz.Authz:
    """Return the authorisation object of the web interface.

    The role matchers are the POSIX groups, the build owner,
    `role_matchers` and the anonymous session. `RolesFromOwner` compares
    only the email.

    Args:
        rules: The rules, from `allow_rules`.
        role_matchers: The role matchers of the codebases.
        group_prefix: The prefix of the POSIX groups that give roles.
    """
    return buildbot.www.authz.Authz(
        allowRules=list(rules),
        roleMatchers=[
            roles.RolesFromGroups(groupPrefix=group_prefix),
            roles.RolesFromOwner(role=ROLE_BUILD_OWNER),
            *role_matchers,
            RolesFromAnonymous(),
        ],
    )
