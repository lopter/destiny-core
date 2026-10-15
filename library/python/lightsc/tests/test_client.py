# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""End-to-end tests against the `fake_lightsd` stand-in.

Everything here goes over a real socket, so a case covers the whole path:
request serialisation, framing, pending-call bookkeeping and response mapping.
"""

import asyncio
import functools
import tempfile
from pathlib import Path
from typing import Any

import pytest

import lightsc
from lightsc import client, exceptions, requests, responses, structs

from . import fake_lightsd

# Two bulbs in the shape lightsd reports them, extra underscore-prefixed keys
# included: the client has to ignore the ones it has no field for.
_BULB_STATES: list[dict[str, Any]] = [
    {
        "_lifx": {"addr": "d0:73:d5:20:4e:a4"},
        "_model": "BR30+",
        "_vendor": "LIFX",
        "hsbk": [0, 0, 0.749614, 2574],
        "power": True,
        "label": "fugu",
        "tags": [],
    },
    {
        "_lifx": {"addr": "d0:73:d5:02:4e:2b"},
        "_model": "Original 1000",
        "_vendor": "LIFX",
        "hsbk": [120.0, 0.5, 1, 3500],
        "power": False,
        "label": "bottom",
        "tags": ["all", "tower"],
    },
]

_EXPECTED_BULBS = [
    structs.LightBulb(
        label="fugu",
        power=True,
        h=0,
        s=0,
        b=0.749614,
        k=2574,
        tags=[],
    ),
    structs.LightBulb(
        label="bottom",
        power=False,
        h=120.0,
        s=0.5,
        b=1,
        k=3500,
        tags=["all", "tower"],
    ),
]


def _reply_light_state(request: dict[str, Any]) -> dict[str, Any] | None:
    if request["method"] == "get_light_state":
        return fake_lightsd.ok(request=request, result=_BULB_STATES)
    return fake_lightsd.ok(request=request, result=True)


def test_apply_get_light_state() -> None:
    async def scenario() -> responses.Response:
        async with fake_lightsd.serve(reply=_reply_light_state) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                return await lightsd.apply(
                    req=requests.GetLightState(targets=["*"])
                )
            finally:
                await lightsd.close()

    state = asyncio.run(scenario())

    assert isinstance(state, responses.LightsState)
    assert state.bulbs == _EXPECTED_BULBS


def test_apply_sends_the_documented_parameters() -> None:
    """The JSON-RPC method name and the parameter order are the contract."""

    async def scenario() -> list[dict[str, Any]]:
        async with fake_lightsd.serve(reply=_reply_light_state) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                _ = await lightsd.apply(
                    req=requests.SetLightFromHSBK(
                        targets=["fugu"],
                        h=0.0,
                        s=1.0,
                        b=1.0,
                        k=3500,
                        transition_ms=600,
                    )
                )
            finally:
                await lightsd.close()
            return fake.requests

    sent = asyncio.run(scenario())

    assert len(sent) == 1
    assert sent[0]["jsonrpc"] == "2.0"
    assert sent[0]["method"] == "set_light_from_hsbk"
    assert sent[0]["params"] == [["fugu"], 0.0, 1.0, 1.0, 3500, 600]


def test_apply_raises_the_error_lightsd_returned() -> None:
    reply = functools.partial(
        fake_lightsd.error, code=-32602, message="no such bulb"
    )

    async def scenario() -> None:
        async with fake_lightsd.serve(reply=reply) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                _ = await lightsd.apply(req=requests.PowerOn(targets=["nope"]))
            finally:
                await lightsd.close()

    with pytest.raises(exceptions.LightsClientError) as excinfo:
        asyncio.run(scenario())

    message = str(excinfo.value)
    assert "no such bulb" in message
    assert "-32602" in message


def test_apply_times_out_when_lightsd_stays_silent() -> None:
    def reply(request: dict[str, Any]) -> dict[str, Any] | None:
        return None

    async def scenario() -> None:
        async with fake_lightsd.serve(reply=reply) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                _ = await lightsd.apply(
                    req=requests.PowerOn(targets=["fugu"]), timeout=0.1
                )
            finally:
                await lightsd.close()

    with pytest.raises(exceptions.LightsClientTimeoutError) as excinfo:
        asyncio.run(scenario())

    assert "0.1s" in str(excinfo.value)


def test_a_response_for_an_unknown_request_is_ignored() -> None:
    """A late or bogus id used to raise KeyError and kill the read loop.

    The first apply gets an answer addressed to nobody and times out; the
    client has to still be listening for the second one.
    """

    def reply(request: dict[str, Any]) -> dict[str, Any] | None:
        if request["method"] == "power_on":
            stale = dict(request, id="not-a-pending-call")
            return fake_lightsd.ok(request=stale, result=True)
        return fake_lightsd.ok(request=request, result=True)

    async def scenario() -> responses.Response:
        async with fake_lightsd.serve(reply=reply) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                with pytest.raises(exceptions.LightsClientTimeoutError):
                    _ = await lightsd.apply(
                        req=requests.PowerOn(targets=["fugu"]), timeout=0.1
                    )
                return await lightsd.apply(
                    req=requests.PowerOff(targets=["fugu"])
                )
            finally:
                await lightsd.close()

    answer = asyncio.run(scenario())

    assert answer == responses.Bool(value=True)


def test_batch_answers_are_mapped_in_order() -> None:
    async def scenario() -> client.LightsCommandBatch:
        async with fake_lightsd.serve(reply=_reply_light_state) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                async with lightsd.batch() as batch:
                    batch.append(req=requests.PowerOn(targets=["fugu"]))
                    batch.append(req=requests.GetLightState(targets=["fugu"]))
                return batch
            finally:
                await lightsd.close()

    batch = asyncio.run(scenario())

    assert batch.exceptions == []
    assert batch.responses == [
        responses.Bool(value=True),
        responses.LightsState(bulbs=_EXPECTED_BULBS),
    ]


def test_batch_collects_the_errors_lightsd_returned() -> None:
    def reply(request: dict[str, Any]) -> dict[str, Any] | None:
        if request["method"] == "power_off":
            return fake_lightsd.error(
                request=request, code=-32602, message="no such bulb"
            )
        return fake_lightsd.ok(request=request, result=True)

    async def scenario() -> client.LightsCommandBatch:
        async with fake_lightsd.serve(reply=reply) as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                async with lightsd.batch() as batch:
                    batch.append(req=requests.PowerOn(targets=["fugu"]))
                    batch.append(req=requests.PowerOff(targets=["nope"]))
                return batch
            finally:
                await lightsd.close()

    batch = asyncio.run(scenario())

    assert batch.responses == [responses.Bool(value=True)]
    errors = batch.exceptions
    assert errors is not None and len(errors) == 1
    assert "no such bulb" in str(errors[0])


def test_the_client_reconnects_when_lightsd_hangs_up() -> None:
    """`_reconnect` used to deadlock: it ran in the task it was cancelling."""

    async def scenario() -> tuple[int, responses.Response]:
        serve = fake_lightsd.serve(
            reply=_reply_light_state, drop_after_replies=1
        )
        async with serve as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                _ = await lightsd.apply(req=requests.PowerOn(targets=["fugu"]))
                for _attempt in range(500):
                    if fake.connections >= 2 and lightsd.is_connected:
                        break
                    await asyncio.sleep(0.01)
                answer = await lightsd.apply(
                    req=requests.PowerOff(targets=["fugu"])
                )
                return fake.connections, answer
            finally:
                await lightsd.close()

    connections, answer = asyncio.run(scenario())

    assert connections == 2
    assert answer == responses.Bool(value=True)


def test_a_unix_socket_url_works() -> None:
    async def scenario(path: Path) -> responses.Response:
        serve = fake_lightsd.serve(reply=_reply_light_state, path=path)
        async with serve as fake:
            lightsd = await lightsc.create_async_lightsd_connection(
                url=fake.url
            )
            try:
                return await lightsd.apply(
                    req=requests.GetLightState(targets=["*"])
                )
            finally:
                await lightsd.close()

    # tmp_path is not used here: a unix socket path is capped at ~100 bytes by
    # the kernel and pytest's per-test directory names are long enough to go
    # over it on their own.
    with tempfile.TemporaryDirectory() as rundir:
        path = Path(rundir) / "socket"
        if len(str(path)) > 100:
            pytest.skip(f"{path} is too long for a unix socket path")
        state = asyncio.run(scenario(path=path))

    assert isinstance(state, responses.LightsState)
    assert state.bulbs == _EXPECTED_BULBS


def test_applying_before_connect_says_so() -> None:
    async def scenario() -> None:
        lightsd = client.LightsClient(url="tcp+jsonrpc://127.0.0.1:62010")
        _ = await lightsd.apply(req=requests.PowerOn(targets=["fugu"]))

    with pytest.raises(exceptions.LightsClientError) as excinfo:
        asyncio.run(scenario())

    assert "connect()" in str(excinfo.value)


def test_an_unsupported_request_lists_the_supported_ones() -> None:
    class Nope(requests.Request):
        pass

    async def scenario() -> None:
        lightsd = client.LightsClient(url="tcp+jsonrpc://127.0.0.1:62010")
        _ = await lightsd.apply(req=Nope())

    with pytest.raises(exceptions.LightsClientError) as excinfo:
        asyncio.run(scenario())

    message = str(excinfo.value)
    assert "Nope" in message
    assert "GetLightState" in message
