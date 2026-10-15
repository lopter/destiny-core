# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A round trip against a real lightsd and a real bulb.

This test drives hardware someone is probably in the room with, so it runs
only when BOTH `LIGHTSC_TEST_URL` and `LIGHTSC_TEST_TARGET` are set: there is
deliberately no default target, so that no run can reach every bulb in a home
by accident. It puts the bulbs back the way it found them, power included:

    LIGHTSC_TEST_URL=tcp://lightsd.example.com:62010 \
        LIGHTSC_TEST_TARGET=desk pytest tests/test_live.py

Read the `protocol docs`_ to learn how to format a target.

Two things about reading state back make this test what it is. lightsd answers
`get_light_state` from the state the bulbs last reported to it, so a change
takes about a second to show up, which is why the helpers below poll instead
of sleeping for a fixed time. And a bulb's reported brightness drifts in the
last decimals between two reads of an untouched bulb, which is why the
comparisons have a tolerance.

.. _protocol docs: https://www.lightsd.io/protocol.html#targeting-bulbs
"""

import asyncio
import math
import os
from collections.abc import Callable
from typing import NamedTuple

import pytest

import lightsc
from lightsc import client, requests, responses, structs

_URL = os.environ.get("LIGHTSC_TEST_URL")
_TARGET = os.environ.get("LIGHTSC_TEST_TARGET")

_TRANSITION_MS = 200
_RED_HSBK = (0.0, 1.0, 1.0, 3500)

# How long a change gets to make it back into lightsd's view of the bulbs:
_SETTLE_TIMEOUT = 15.0  # seconds
_POLL_INTERVAL = 0.25  # seconds

# Hue is in degrees over 0-360, saturation and brightness are ratios over
# 0-1, so they do not get the same tolerance:
_HUE_TOLERANCE = 1.0
_RATIO_TOLERANCE = 0.02

pytestmark = pytest.mark.skipif(
    _URL is None or _TARGET is None,
    reason=(
        "set LIGHTSC_TEST_URL to a lightsd url and LIGHTSC_TEST_TARGET to "
        "the bulbs the test may touch to run the live tests"
    ),
)

Bulbs = list[structs.LightBulb]
Predicate = Callable[[Bulbs], bool]


class LiveResult(NamedTuple):
    before: Bulbs
    after: Bulbs
    restored: Bulbs


def test_turn_the_bulbs_red_and_put_them_back() -> None:
    result = asyncio.run(_scenario())

    assert result.before, f"lightsd reported no bulb matching {_TARGET}"
    labels = [bulb.label for bulb in result.before]
    assert [bulb.label for bulb in result.after] == labels
    assert _is_red(bulbs=result.after)
    assert _matches(bulbs=result.restored, expected=result.before)


async def _scenario() -> LiveResult:
    assert _URL is not None
    lightsd = await lightsc.create_async_lightsd_connection(url=_URL)
    try:
        before = await _light_state(lightsd=lightsd)
        try:
            await _set_red(lightsd=lightsd)
            after = await _wait_for(lightsd=lightsd, predicate=_is_red)
        finally:
            await _restore(lightsd=lightsd, bulbs=before)
        restored = await _wait_for(
            lightsd=lightsd,
            predicate=lambda bulbs: _matches(bulbs=bulbs, expected=before),
        )
    finally:
        await lightsd.close()
    return LiveResult(before=before, after=after, restored=restored)


async def _set_red(lightsd: client.LightsClient) -> None:
    h, s, b, k = _RED_HSBK
    async with lightsd.batch() as batch:
        batch.append(req=requests.PowerOn(targets=_targets()))
        batch.append(
            req=requests.SetLightFromHSBK(
                targets=_targets(),
                h=h,
                s=s,
                b=b,
                k=k,
                transition_ms=_TRANSITION_MS,
            )
        )
    assert batch.exceptions == []


async def _restore(lightsd: client.LightsClient, bulbs: Bulbs) -> None:
    async with lightsd.batch() as batch:
        for bulb in bulbs:
            power = requests.PowerOn if bulb.power else requests.PowerOff
            batch.append(req=power(targets=[bulb.label]))
            batch.append(
                req=requests.SetLightFromHSBK(
                    targets=[bulb.label],
                    h=bulb.h,
                    s=bulb.s,
                    b=bulb.b,
                    k=bulb.k,
                    transition_ms=_TRANSITION_MS,
                )
            )
    assert batch.exceptions == []


async def _wait_for(
    lightsd: client.LightsClient, predicate: Predicate
) -> Bulbs:
    """Poll until `predicate` holds, or until the deadline.

    On a timeout this returns the last state it read rather than failing, so
    that the caller's assertion is the one that reports what went wrong.
    """

    deadline = asyncio.get_running_loop().time() + _SETTLE_TIMEOUT
    while True:
        bulbs = await _light_state(lightsd=lightsd)
        if predicate(bulbs):
            return bulbs
        if asyncio.get_running_loop().time() >= deadline:
            return bulbs
        await asyncio.sleep(_POLL_INTERVAL)


def _targets() -> list[str]:
    # The module is skipped when _TARGET is unset, so this only ever runs
    # with a target in hand; the assertion is what tells mypy so.
    assert _TARGET is not None
    return [_TARGET]


async def _light_state(lightsd: client.LightsClient) -> Bulbs:
    req = requests.GetLightState(targets=_targets())
    state = await lightsd.apply(req=req)
    assert isinstance(state, responses.LightsState)
    return sorted(state.bulbs, key=lambda bulb: bulb.label)


def _is_red(bulbs: Bulbs) -> bool:
    h, s, b, k = _RED_HSBK
    return all(
        bulb.power is True
        and _close(bulb.h, h, _HUE_TOLERANCE)
        and _close(bulb.s, s, _RATIO_TOLERANCE)
        and _close(bulb.b, b, _RATIO_TOLERANCE)
        and bulb.k == k
        for bulb in bulbs
    )


def _matches(bulbs: Bulbs, expected: Bulbs) -> bool:
    if len(bulbs) != len(expected):
        return False
    return all(
        bulb.label == want.label
        and bulb.power == want.power
        and bulb.k == want.k
        and _close(bulb.h, want.h, _HUE_TOLERANCE)
        and _close(bulb.s, want.s, _RATIO_TOLERANCE)
        and _close(bulb.b, want.b, _RATIO_TOLERANCE)
        for bulb, want in zip(bulbs, expected)
    )


def _close(value: float, expected: float, tolerance: float) -> bool:
    return math.isclose(value, expected, rel_tol=0.0, abs_tol=tolerance)
