# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the failure budget of the server, and its use in
`authenticate`."""

import os
import pwd
import time
from dataclasses import dataclass
from typing import NamedTuple

import pytest
from dobles import (  # type: ignore[import-untyped]
    ClassDouble,
    InstanceDouble,
    expect,
    expect_constructor,
    patch,
)

from hass_pam_authenticate import server, types

MAX_FAILURES = 3
WINDOW_SEC = 60.0


@pytest.fixture
def failure_budget() -> server.FailureBudget:
    return server.FailureBudget(
        max_failures=MAX_FAILURES,
        window_sec=WINDOW_SEC,
    )


class BudgetCase(NamedTuple):
    #: The monotonic times of the recorded failures.
    failures_at: tuple[float, ...]
    #: The monotonic time of the check.
    checked_at: float
    exhausted: bool
    seconds_until_available: float


_BUDGET_CASES: dict[str, BudgetCase] = {
    "no-failure": BudgetCase(
        failures_at=(),
        checked_at=0.0,
        exhausted=False,
        seconds_until_available=0.0,
    ),
    "under-the-limit": BudgetCase(
        failures_at=(0.0, 1.0),
        checked_at=2.0,
        exhausted=False,
        seconds_until_available=0.0,
    ),
    "at-the-limit": BudgetCase(
        failures_at=(0.0, 1.0, 2.0),
        checked_at=30.0,
        exhausted=True,
        seconds_until_available=30.0,
    ),
    "oldest-leaves-at-window-end": BudgetCase(
        failures_at=(0.0, 1.0, 2.0),
        checked_at=WINDOW_SEC,
        exhausted=False,
        seconds_until_available=0.0,
    ),
    "oldest-left-before-last-record": BudgetCase(
        failures_at=(0.0, 61.0, 62.0),
        checked_at=62.0,
        exhausted=False,
        seconds_until_available=0.0,
    ),
}


@pytest.mark.parametrize(
    "failures_at, checked_at, exhausted, seconds_until_available",
    tuple(_BUDGET_CASES.values()),
    ids=tuple(_BUDGET_CASES),
)
def test_failure_budget(
    failure_budget: server.FailureBudget,
    failures_at: tuple[float, ...],
    checked_at: float,
    exhausted: bool,
    seconds_until_available: float,
) -> None:
    # `record_failure` reads the clock once for each failure, and each
    # check reads it once.
    clock_reads = (*failures_at, checked_at, checked_at)
    expect(time).monotonic.and_return(*clock_reads).exactly(
        len(clock_reads)
    ).times
    for _ in failures_at:
        failure_budget.record_failure()
    assert failure_budget.is_exhausted() is exhausted
    remaining = failure_budget.seconds_until_available()
    assert remaining == pytest.approx(seconds_until_available)


@dataclass(frozen=True)
class AuthenticateCase:
    budget_exhausted: bool
    #: The answer of PAM, or None if the server must not call PAM.
    pam_accepts: bool | None


_AUTHENTICATE_CASES: dict[str, AuthenticateCase] = {
    "budget-exhausted": AuthenticateCase(
        budget_exhausted=True,
        pam_accepts=None,
    ),
    "wrong-password": AuthenticateCase(
        budget_exhausted=False,
        pam_accepts=False,
    ),
    "right-password": AuthenticateCase(
        budget_exhausted=False,
        pam_accepts=True,
    ),
}


@pytest.fixture(
    params=tuple(_AUTHENTICATE_CASES.values()),
    ids=tuple(_AUTHENTICATE_CASES),
)
def authenticate_case(request: pytest.FixtureRequest) -> AuthenticateCase:
    result: AuthenticateCase = request.param
    return result


@pytest.fixture
def account() -> pwd.struct_passwd:
    """Return the account of the test process.

    The server reads the real name of the account after a success, thus
    the account must exist.
    """
    return pwd.getpwuid(os.getuid())


@pytest.fixture
def request_for_authenticate(
    account: pwd.struct_passwd,
) -> types.AuthenticateRequest:
    return types.AuthenticateRequest(
        username=account.pw_name,
        password="correct horse battery staple",
    )


@pytest.fixture
def expected_response(
    authenticate_case: AuthenticateCase,
    account: pwd.struct_passwd,
) -> types.AuthenticateResponse:
    if authenticate_case.pam_accepts:
        return types.AuthenticateResponse(
            ok=True,
            real_name=account.pw_gecos,
            local_only=True,
        )
    return types.AuthenticateResponse.denied()


def test_authenticate(
    authenticate_case: AuthenticateCase,
    failure_budget: server.FailureBudget,
    request_for_authenticate: types.AuthenticateRequest,
    expected_response: types.AuthenticateResponse,
) -> None:
    expect(failure_budget).is_exhausted.and_return(
        authenticate_case.budget_exhausted
    ).once()
    # Only the warning of a refused request reads it.
    seconds_until_available = expect(
        failure_budget
    ).seconds_until_available.and_return(WINDOW_SEC)

    authenticator = InstanceDouble(
        "pam.PamAuthenticator",
        code=7,
        reason="Authentication failure",
    )
    authenticator_class = ClassDouble("pam.PamAuthenticator")
    patch("pam.PamAuthenticator", authenticator_class)
    constructor = expect_constructor(authenticator_class)
    constructor.and_return(authenticator)
    pam_call = expect(authenticator).authenticate.with_args(
        username=request_for_authenticate.username,
        password=request_for_authenticate.password,
        service=server.PAM_SERVICE,
    )
    record_failure = expect(failure_budget).record_failure
    if authenticate_case.pam_accepts is None:
        seconds_until_available.once()
        constructor.never()
        pam_call.never()
        record_failure.never()
    else:
        seconds_until_available.never()
        constructor.once()
        pam_call.and_return(authenticate_case.pam_accepts).once()
        if authenticate_case.pam_accepts:
            record_failure.never()
        else:
            record_failure.once()

    response = server.authenticate(
        failure_budget,
        remote_users=frozenset(),
        request=request_for_authenticate,
    )

    assert response == expected_response
