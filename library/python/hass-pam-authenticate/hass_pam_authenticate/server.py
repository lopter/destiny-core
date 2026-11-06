# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import functools
import logging
import pam
import pwd
import socketserver
import time

from collections.abc import Callable

from clan_destiny.common import netstrings, systemd

from . import types

logger = logging.getLogger("server")

PAM_SERVICE = "hass-pam-authenticate"


@click.command()
@click.option(
    "--remote-user",
    help="Do not set `local_only` for this user",
    multiple=True,
)
@click.pass_context
def server(ctx: click.Context, remote_user: tuple[str, ...]) -> None:
    class BoundHandler(Handler):
        remote_users = frozenset(remote_user)

    server = systemd.UnixStreamServer(ctx.obj.socket_name, BoundHandler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


class Handler(socketserver.StreamRequestHandler):
    """Answer one authenticate request on one connection."""

    # The server serves one connection at a time, thus a silent peer
    # blocks the other ones until this timeout.
    timeout = 10.0

    remote_users: frozenset[str]

    def handle(self) -> None:
        try:
            # Do not use `self.rfile`. It is buffered, thus it can keep
            # bytes that the session must see.
            frame = types.Session(self.connection.recv).read_one()
        except (netstrings.errors.Error, TimeoutError) as ex:
            logger.warning(f"Could not read the request: {ex}")
            return
        if frame is None:
            return
        try:
            request = types.AuthenticateRequest.from_frame(frame)
        except types.InvalidMessage as ex:
            logger.warning(f"Refused the request: {ex}")
            response = types.AuthenticateResponse.denied()
        else:
            response = authenticate(self.remote_users, request)
        # `StreamRequestHandler` sets `wbufsize` to 0, thus the write goes
        # to the socket in full.
        self.wfile.write(response.to_frame())


def rate_limit[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    call_times: list[float] = []

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        now = time.monotonic()
        # Remove calls older than 60 seconds
        while call_times and now - call_times[0] > 60:
            call_times.pop(0)
        if len(call_times) >= 4:
            msg = f"Called {call_times} in the past minute, sleeping for 5s"
            logger.warning(msg)
            time.sleep(5)
        call_times.append(now)
        return fn(*args, **kwargs)

    return wrapper


@rate_limit
def authenticate(
    remote_users: frozenset[str],
    request: types.AuthenticateRequest,
) -> types.AuthenticateResponse:
    authenticator = pam.PamAuthenticator()
    username = request.username
    if authenticator.authenticate(
        username=username,
        password=request.password,
        service=PAM_SERVICE,
    ):
        return types.AuthenticateResponse(
            ok=True,
            real_name=pwd.getpwnam(username).pw_gecos,
            local_only=username not in remote_users,
        )
    logger.info(
        f"Authentication failed for {username}: "
        f"code={authenticator.code}, reason={authenticator.reason}"
    )
    return types.AuthenticateResponse.denied()
