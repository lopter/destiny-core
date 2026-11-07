# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import collections
import logging
import pam
import pwd
import socketserver
import time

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
@click.option(
    "--max-failures",
    type=click.IntRange(min=1),
    default=10,
    show_default=True,
    help=(
        "The failed authentications, of all users together, in one window. "
        "Past this number, the server refuses each request without calling "
        "PAM."
    ),
)
@click.option(
    "--failure-window",
    "failure_window_sec",
    type=click.FloatRange(min=0, min_open=True),
    default=60.0,
    show_default=True,
    help="The length in seconds of the window of `--max-failures`.",
)
@click.pass_context
def server(
    ctx: click.Context,
    remote_user: tuple[str, ...],
    max_failures: int,
    failure_window_sec: float,
) -> None:
    class BoundHandler(Handler):
        remote_users = frozenset(remote_user)
        failure_budget = FailureBudget(
            max_failures=max_failures,
            window_sec=failure_window_sec,
        )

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
    failure_budget: FailureBudget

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
            response = authenticate(
                self.failure_budget,
                self.remote_users,
                request,
            )
        # `StreamRequestHandler` sets `wbufsize` to 0, thus the write goes
        # to the socket in full.
        self.wfile.write(response.to_frame())


def authenticate(
    failure_budget: FailureBudget,
    remote_users: frozenset[str],
    request: types.AuthenticateRequest,
) -> types.AuthenticateResponse:
    username = request.username
    if failure_budget.is_exhausted():
        logger.warning(
            f"Refused the request for {username} without calling PAM: "
            f"{failure_budget.max_failures} authentications failed in the "
            f"past {failure_budget.window_sec:.0f}s, the next request is "
            f"accepted in {failure_budget.seconds_until_available():.0f}s"
        )
        return types.AuthenticateResponse.denied()
    authenticator = pam.PamAuthenticator()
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
    failure_budget.record_failure()
    logger.info(
        f"Authentication failed for {username}: "
        f"code={authenticator.code}, reason={authenticator.reason}"
    )
    return types.AuthenticateResponse.denied()


class FailureBudget:
    """Count the failed authentications in a sliding window.

    The count is the same for all users, because the client does not
    give the address of the user. pam_faillock counts the failures of
    each user.

    The server refuses a request at once when the budget is exhausted,
    instead of waiting: it serves one connection at a time, thus a wait
    would also delay the requests of the other users.
    """

    def __init__(self, max_failures: int, window_sec: float) -> None:
        self.max_failures = max_failures
        self.window_sec = window_sec
        self._failures: collections.deque[float] = collections.deque()

    def is_exhausted(self) -> bool:
        self._forget_expired(now=time.monotonic())
        return len(self._failures) >= self.max_failures

    def seconds_until_available(self) -> float:
        """Return the time until the oldest failure leaves the window."""
        now = time.monotonic()
        self._forget_expired(now=now)
        if len(self._failures) < self.max_failures:
            return 0.0
        return self._failures[0] + self.window_sec - now

    def record_failure(self) -> None:
        now = time.monotonic()
        self._forget_expired(now=now)
        self._failures.append(now)

    def _forget_expired(self, now: float) -> None:
        while self._failures and now - self._failures[0] >= self.window_sec:
            self._failures.popleft()
