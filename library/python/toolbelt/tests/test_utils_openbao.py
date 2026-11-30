# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `utils.openbao`: which OpenBao a command reaches, and what a
person reads when a call fails."""

import contextlib
from typing import NamedTuple

import click
import hvac  # type: ignore[import-untyped]
import pytest
import requests

from clan_destiny.openbao import testing
from toolbelt.commands import utils

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


def test_client_reaches_the_openbao_of_the_environment(
    bao_dev: testing.BaoDev,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BAO_ADDR", bao_dev.addr)
    for name in ("BAO_CACERT", "BAO_TLS_SERVER_NAME", "BAO_CLIENT_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    # `bao` uses this token; the client uses the one it is given.
    monkeypatch.setenv("BAO_TOKEN", "the-token-of-the-caller")

    client = utils.openbao.client(token=bao_dev.root_token)

    assert client.auth.token.lookup_self()["data"]["policies"] == ["root"]


def test_client_needs_the_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BAO_ADDR", raising=False)

    with pytest.raises(click.ClickException) as raised:
        _ = utils.openbao.client(token=None)

    assert "BAO_ADDR is not set" in raised.value.message


class ErrorCase(NamedTuple):
    error: BaseException | None
    expected: ExpectedOutcome


_ERROR_CASES: dict[str, ErrorCase] = {
    "no-error": ErrorCase(error=None, expected=contextlib.nullcontext()),
    "openbao-refused": ErrorCase(
        error=hvac.exceptions.Forbidden(
            errors=["permission denied"], method="post", url="https://x/v1/y"
        ),
        expected=pytest.raises(
            click.ClickException,
            match=r"OpenBao refused a call \(Forbidden\): permission denied",
        ),
    ),
    "openbao-not-reached": ErrorCase(
        error=requests.ConnectionError("connection refused"),
        expected=pytest.raises(
            click.ClickException,
            match="Cannot reach OpenBao: connection refused. Check BAO_ADDR",
        ),
    ),
    "a-message-of-the-command": ErrorCase(
        error=click.ClickException("Declined."),
        expected=pytest.raises(click.ClickException, match="^Declined.$"),
    ),
    "an-error-of-this-program": ErrorCase(
        error=KeyError("data"), expected=pytest.raises(KeyError)
    ),
    # The clean-up of `request-cert` needs it.
    "the-end-of-the-command": ErrorCase(
        error=SystemExit(143), expected=pytest.raises(SystemExit)
    ),
}


@pytest.mark.parametrize(
    argnames="error, expected",
    argvalues=tuple(_ERROR_CASES.values()),
    ids=tuple(_ERROR_CASES),
)
def test_report_errors(
    error: BaseException | None,
    expected: ExpectedOutcome,
) -> None:
    @utils.openbao.report_errors
    def command(answer: str) -> str:
        if error is not None:
            raise error
        return answer

    with expected:
        assert command(answer="done") == "done"
