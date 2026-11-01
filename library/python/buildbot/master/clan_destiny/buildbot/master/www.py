# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The configuration of the web interface.

The master listens on a unix socket, not on a port. Only nginx can
connect to the socket, and `RemoteUserAuth` trusts the identity header
from any connection. nginx adds the `Secure`, `HttpOnly` and `SameSite`
cookie attributes. nginx also refuses a websocket with an incorrect
`Origin`, because the buildbot websocket only checks the cookie.
`change_hook_dialects` is not set, so the web interface cannot create
changes.
"""

from typing import Any

import buildbot.www.auth
import buildbot.www.authz

from clan_destiny.buildbot.master import auth, settings
from clan_destiny.buildbot.master.constants.globals import COOKIE_EXPIRATION

#: The only check that `RemoteUserAuth` does on the header. It uses
#: `re.match`, which anchors the start, so the pattern anchors only the end.
HEADER_RE = r"(?P<username>[a-z][a-z0-9_-]{0,31})$"

#: The interval between websocket pings. Without pings, nginx closes an
#: idle connection after its read timeout.
WS_PING_INTERVAL_SEC = 60


def initialize(
    authorisation: buildbot.www.authz.Authz,
) -> dict[str, Any]:
    """Return the value of `c['www']`.

    Args:
        authorisation: The authorisation rules of the web interface.
    """
    web = settings.current().web
    return {
        "port": web.socket_descriptor,
        "auth": buildbot.www.auth.RemoteUserAuth(
            header=web.auth_header,
            headerRegex=HEADER_RE,
            userInfoProvider=auth.ClanUserInfoProvider(
                email_domain=web.email_domain
            ),
        ),
        "authz": authorisation,
        "cookie_expiration_time": COOKIE_EXPIRATION,
        "ws_ping_interval": WS_PING_INTERVAL_SEC,
        "plugins": {
            "waterfall_view": True,
            "console_view": True,
            "grid_view": True,
        },
    }
