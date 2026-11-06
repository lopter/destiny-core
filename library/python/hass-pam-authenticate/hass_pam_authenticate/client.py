# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import socket
import sys

from pathlib import Path

from clan_destiny.common import netstrings

from . import types

#: The time in seconds for each socket operation. It is longer than the
#: delay of the rate limit of the server plus the delay of PAM after a
#: failure.
TIMEOUT = 10.0


@click.command()
@click.option("--username", envvar="username", required=True, show_envvar=True)
@click.option("--password", envvar="password", required=True, show_envvar=True)
@click.pass_context
def client(ctx: click.Context, username: str, password: str) -> None:
    try:
        request = types.AuthenticateRequest(username, password)
    except types.InvalidMessage as ex:
        raise click.ClickException(f"refusing the credentials: {ex}") from ex
    response = authenticate(ctx.obj.socket_path, request)
    print(f"name = {response.real_name}")
    print("group = system-users")
    print(f"local_only = {'true' if response.local_only else 'false'}")
    sys.exit(0 if response.ok else 1)


def authenticate(
    socket_path: Path,
    request: types.AuthenticateRequest,
) -> types.AuthenticateResponse:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(TIMEOUT)
        try:
            sock.connect(str(socket_path))
            sock.sendall(request.to_frame())
            sock.shutdown(socket.SHUT_WR)
            frame = types.Session(sock.recv).read_one()
        except OSError as ex:
            raise click.ClickException(
                f"could not get an answer from the server at "
                f"{socket_path}: {ex}"
            ) from ex
        except netstrings.errors.Error as ex:
            raise click.ClickException(
                f"the answer of the server is not readable: {ex}"
            ) from ex
    if frame is None:
        raise click.ClickException(
            "the server closed the connection without an answer, see "
            "its journal for the reason"
        )
    try:
        return types.AuthenticateResponse.from_frame(frame)
    except types.InvalidMessage as ex:
        msg = f"the server sent an answer that this client cannot read: {ex}"
        raise click.ClickException(msg) from ex
