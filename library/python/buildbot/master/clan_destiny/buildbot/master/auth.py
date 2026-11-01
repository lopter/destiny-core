# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""User information for the identity that nginx sends.

nginx does the PAM authentication. The buildbot `CustomAuth` calls its
check synchronously on the reactor, so a PAM call there blocks all
traffic.

`RemoteUserAuth` only checks the header against a regular expression.
Only nginx can connect to the socket of the master, so only nginx can
send the header. A `location` with a `proxy_set_header` does not inherit
the `proxy_set_header` directives of the `server`. Thus, nginx must set
the header in each `location` that proxies to the master.
"""

import grp
import logging
import pwd

import buildbot.www.auth
from twisted.internet import defer, threads

logger = logging.getLogger(__name__)


class ClanUserInfoProvider(buildbot.www.auth.UserInfoProviderBase):
    """Supply the `email` and `groups` of a user for the roles of authz.py.

    The owner matcher of buildbot compares only the email. Without an
    email, the owner roles never match. The lookup blocks, so it runs in a
    thread.

    Args:
        email_domain: The domain of the email address of each user.
    """

    def __init__(self, email_domain: str) -> None:
        self._email_domain: str = email_domain

    # buildbot declares `Deferred[dict[str, str]]` as the return type
    # (`buildbot/www/auth.py:97`), but `groups` is a list.
    def getUserInfo(  # type: ignore[override]
        self, username: str
    ) -> defer.Deferred[dict[str, object]]:
        return threads.deferToThread(self._lookup, username)

    def _lookup(self, username: str) -> dict[str, object]:
        try:
            entry = pwd.getpwnam(username)
        except KeyError:
            # PAM and the passwd database do not agree. Without groups,
            # authz gives no permissions.
            logger.warning("no passwd entry for %r", username)
            return {
                "email": f"{username}@{self._email_domain}",
                "full_name": username,
                "groups": [],
            }
        groups = [
            group.gr_name
            for group in grp.getgrall()
            if username in group.gr_mem
        ]
        primary = grp.getgrgid(entry.pw_gid).gr_name
        if primary not in groups:
            groups.append(primary)
        return {
            "email": f"{username}@{self._email_domain}",
            "full_name": entry.pw_gecos.split(",", 1)[0] or username,
            "groups": groups,
        }
