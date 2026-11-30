# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""OpenBao for the commands: the client of `clan_destiny.openbao`, for the
server that the environment names, with errors that a person can read."""

import click
import functools
import hvac  # type: ignore[import-untyped]
import requests

from collections.abc import Callable

import clan_destiny.openbao


def client(token: str | None) -> clan_destiny.openbao.Client:
    """Make a client for the OpenBao that `BAO_ADDR` names. It sends
    `token`, or no token for a login."""
    try:
        return clan_destiny.openbao.Client.from_environment(token)
    except clan_destiny.openbao.Error as ex:
        raise click.ClickException(f"Cannot reach OpenBao: {ex}.")


def report_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Turn a failed call to OpenBao in `fn` into a message for the user."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except hvac.exceptions.VaultError as ex:
            raise click.ClickException(
                f"OpenBao refused a call ({type(ex).__name__}): {ex}"
            )
        except requests.RequestException as ex:
            raise click.ClickException(
                f"Cannot reach OpenBao: {ex}. Check BAO_ADDR, BAO_CACERT and "
                f"BAO_TLS_SERVER_NAME."
            )

    return wrapper
