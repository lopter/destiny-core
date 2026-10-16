# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""An asyncio JSON-RPC client for lightsd.

lightsd speaks JSON-RPC 2.0 over a stream socket and writes its responses
back-to-back with no framing of any kind, which is what most of the machinery
below is about: see `AsyncJSONRPCLightsClient._dispatch_responses`.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import dataclasses
import functools
import json
import locale
import logging
import os
import types
import urllib.parse
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from typing import Any, NamedTuple, Self

from . import exceptions, requests, responses

logger = logging.getLogger("library.python.lightsc")

# Schemes accepted in a lightsd url. The `+jsonrpc` suffix is what lightsd's
# own protocol documentation uses; the bare schemes are what lightsd's
# `--listen` options take, and accepting both means a url can be copied from
# either place:
_UNIX_SCHEMES = ("unix", "unix+jsonrpc")
_TCP_SCHEMES = ("tcp", "tcp+jsonrpc")


@contextlib.asynccontextmanager
async def create_async_lightsd_connection(
    url: str | None = None,
) -> AsyncGenerator[AsyncJSONRPCLightsClient]:
    client = AsyncJSONRPCLightsClient(
        url=url if url is not None else await get_lightsd_unix_socket_async()
    )
    await client.connect()
    try:
        yield client
    finally:
        await client.close()


def create_lightsd_connection(url: str | None = None) -> None:
    raise NotImplementedError("Sorry, no synchronous client available yet")


async def get_lightsd_unix_socket_async() -> str:
    argv = ["lightsd", "--rundir"]
    lightsdrundir = None
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError:  # couldn't find the lightsd bin
        pass
    else:
        stdout, _stderr = await process.communicate()
        encoding = locale.getpreferredencoding(do_setlocale=False)
        rundir = stdout.decode(encoding).strip()
        if process.returncode == 0 and rundir:
            lightsdrundir = rundir

    if lightsdrundir is None:
        lightsdrundir = "build"
        logger.warning(
            "Couldn't infer lightsd's runtime directory, is lightsd "
            f"installed and in PATH? Trying {lightsdrundir}…"
        )

    return "unix+jsonrpc://" + os.path.join(lightsdrundir, "socket")


class AsyncJSONRPCLightsClient:
    READ_SIZE = 8192
    TIMEOUT = 2  # seconds
    ENCODING = "utf-8"
    # A response lightsd cannot finish writing, or writes malformed, would
    # otherwise make the receive buffer grow without a bound:
    MAX_BUFFER_SIZE = 1 << 20  # bytes

    def __init__(
        self,
        url: str,
        encoding: str = ENCODING,
        timeout: float = TIMEOUT,
        read_size: int = READ_SIZE,
    ) -> None:
        self.url = url
        self.encoding = encoding
        self.timeout = timeout
        self.read_size = read_size
        self._pending_calls: dict[str, _JSONRPCCall] = {}
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._listen_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        open_connection = self._make_open_connection()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                open_connection(limit=self.read_size),
                timeout=self.timeout,
            )
        except (OSError, TimeoutError) as ex:
            raise exceptions.LightsClientError(
                f"Could not connect to lightsd at {self.url}: {ex}"
            ) from ex
        self._listen_task = asyncio.create_task(self._listen())

    async def apply(
        self, req: requests.Request, timeout: float = TIMEOUT
    ) -> responses.Response:
        method = _lookup_jsonrpc_method(req=req)
        call = _JSONRPCCall(
            method=method.name, params=req.params, timeout=timeout
        )
        result = (await self._jsonrpc_execute(pipeline=[call]))[call.id]
        if isinstance(result, BaseException):
            raise result
        return method.map_result(result)

    def batch(self) -> _AsyncJSONRPCBatch:
        return _AsyncJSONRPCBatch(client=self)

    @property
    def is_connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def close(self) -> None:
        listen_task, self._listen_task = self._listen_task, None
        reconnect_task, self._reconnect_task = self._reconnect_task, None
        await _cancel_task(task=reconnect_task)
        await _cancel_task(task=listen_task)

        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            if writer.can_write_eof():
                writer.write_eof()
            writer.close()
            # wait_closed re-raises whatever broke the connection; we are
            # tearing it down, so there is nothing left to do about it:
            with contextlib.suppress(OSError):
                await writer.wait_closed()

        self._fail_pending_calls(
            exception=exceptions.LightsClientError(
                f"The connection to lightsd at {self.url} was closed"
            )
        )

    def _make_open_connection(self) -> Callable[..., Any]:
        parts = urllib.parse.urlparse(self.url)
        cannot = f"Cannot connect to {self.url}"
        if parts.scheme in _UNIX_SCHEMES:
            path = os.path.join(parts.netloc, parts.path)
            path = path.rstrip(os.path.sep)
            if not path:
                raise ValueError(
                    f"{cannot}: a unix url needs the path to lightsd's "
                    "socket, for example unix+jsonrpc:///run/lightsd/socket"
                )
            return functools.partial(asyncio.open_unix_connection, path=path)
        if parts.scheme in _TCP_SCHEMES:
            if parts.hostname is None or parts.port is None:
                raise ValueError(
                    f"{cannot}: a tcp url needs both a host and a port, "
                    "for example tcp+jsonrpc://localhost:62010"
                )
            return functools.partial(
                asyncio.open_connection,
                host=parts.hostname,
                port=parts.port,
            )
        scheme = parts.scheme if parts.scheme else "(none)"
        supported = ", ".join(f"{s}://" for s in _UNIX_SCHEMES + _TCP_SCHEMES)
        raise ValueError(
            f"{cannot}: unsupported scheme {scheme}, lightsc supports "
            f"{supported}"
        )

    async def _jsonrpc_execute(
        self, pipeline: list[_JSONRPCCall]
    ) -> dict[str, Any]:
        if not pipeline:
            return {}
        if self._writer is None:
            raise exceptions.LightsClientError(
                f"Not connected to lightsd at {self.url}, call connect() first"
            )

        payloads = [call.request for call in pipeline]
        for payload in payloads:
            logger.info("Request {id}: {method}({params})".format(**payload))

        # The calls go into _pending_calls before the request is written:
        # _listen runs in its own task and would otherwise have nowhere to
        # hand a response that comes back while this coroutine is suspended
        # in drain():
        loop = asyncio.get_running_loop()
        for call in pipeline:
            self._pending_calls[call.id] = call
            timed_out = exceptions.LightsClientTimeoutError(
                f"lightsd at {self.url} did not answer request "
                f"{call.id} ({call.method}) within {call.timeout}s"
            )
            call.timeout_handle = loop.call_later(
                call.timeout,
                functools.partial(
                    self._settle_exception,
                    id=call.id,
                    exception=timed_out,
                ),
            )

        single = len(payloads) == 1
        document = json.dumps(payloads[0] if single else payloads)
        wire = document.encode(encoding=self.encoding, errors="surrogateescape")
        try:
            self._writer.write(wire)
            await self._writer.drain()
        except OSError as ex:
            error = exceptions.LightsClientError(
                f"Could not send {len(payloads)} request(s) to lightsd "
                f"at {self.url}: {ex}"
            )
            for call in pipeline:
                self._settle_exception(id=call.id, exception=error)
            raise error from ex

        futures = [call.response for call in pipeline]
        results = await asyncio.gather(*futures, return_exceptions=True)
        return {call.id: result for call, result in zip(pipeline, results)}

    async def _listen(self) -> None:
        try:
            await self._read_responses()
        except asyncio.CancelledError:
            raise
        # Whatever went wrong, this task is the only thing holding the
        # pending calls, so it has to hand them the reason before it goes:
        except Exception as ex:  # noqa: BLE001
            reason = f"Lost the connection to lightsd at {self.url}: {ex}"
            logger.error(reason)
            self._fail_pending_calls(
                exception=exceptions.LightsClientError(reason)
            )

    async def _read_responses(self) -> None:
        assert self._reader is not None
        # An incremental decoder keeps a multi-byte character that straddles
        # two reads in its own buffer, so the JSON parser below never sees
        # half of one:
        decoder = codecs.getincrementaldecoder(self.encoding)(
            errors="surrogateescape"
        )
        buf = ""
        while True:
            chunk = await self._reader.read(self.read_size)
            if not chunk:
                logger.info(
                    f"lightsd at {self.url} closed the connection, "
                    "reconnecting…"
                )
                # _reconnect calls close(), which cancels this task: it has to
                # run in a task of its own or it would be cancelling itself.
                # This one returns right away, before _reconnect gets to run.
                self._reconnect_task = asyncio.create_task(self._reconnect())
                return
            buf += decoder.decode(chunk)
            buf = self._dispatch_responses(buf)
            if len(buf) > self.MAX_BUFFER_SIZE:
                raise exceptions.LightsClientError(
                    f"lightsd at {self.url} sent {len(buf)} bytes without "
                    "a complete JSON-RPC response in them"
                )

    def _dispatch_responses(self, buf: str) -> str:
        """Decode and dispatch every complete response in ``buf``.

        Returns what is left of ``buf``: the start of a response lightsd has
        not finished writing yet.

        lightsd writes its responses one after another with no delimiter, so
        the only way to find where one ends is to parse it. `raw_decode`
        returns the offset just past the value it decoded and raises
        ValueError when the value is incomplete, which is exactly the two
        answers this loop needs. It is sound here because every lightsd
        response is a JSON object or array: a truncated one cannot be
        mistaken for a complete value, the way a truncated number could.
        """

        offset = 0
        while True:
            while offset < len(buf) and buf[offset].isspace():
                offset += 1
            if offset == len(buf):
                return ""
            try:
                payload, offset = _JSON_DECODER.raw_decode(buf, offset)
            except ValueError:
                return buf[offset:]
            batch = payload if isinstance(payload, list) else [payload]
            for response in batch:
                self._handle_jsonrpc_response(response=response)

    def _handle_jsonrpc_response(self, response: Any) -> None:
        if not isinstance(response, dict) or "id" not in response:
            logger.warning(
                f"Ignoring a message from lightsd at {self.url} that is not a "
                f"JSON-RPC response: {response!r}"
            )
            return

        id = response["id"]
        error = response.get("error")
        if error is not None:
            code = error.get("code")
            message = error.get("message")
            logger.warning(f"Error on request {id}: {code} - {message}")
            self._settle_exception(
                id=id,
                exception=exceptions.LightsClientError(
                    f"lightsd at {self.url} returned error {code} on "
                    f"request {id}: {message}"
                ),
            )
            return

        result = response.get("result")
        logger.info(f"Response {id}: {result}")
        self._settle_result(id=id, result=result)

    def _settle_result(self, id: str, result: Any) -> None:
        call = self._pop_pending_call(id=id)
        if call is not None and not call.response.done():
            call.response.set_result(result)

    def _settle_exception(self, id: str, exception: Exception) -> None:
        call = self._pop_pending_call(id=id)
        if call is not None and not call.response.done():
            call.response.set_exception(exception)

    def _pop_pending_call(self, id: str) -> _JSONRPCCall | None:
        call = self._pending_calls.pop(id, None)
        if call is None:
            # A response that arrives after its call timed out lands here:
            logger.warning(
                f"Ignoring a response from lightsd at {self.url} for "
                f"request {id}, which is unknown or already settled"
            )
            return None
        if call.timeout_handle is not None:
            call.timeout_handle.cancel()
            call.timeout_handle = None
        return call

    def _fail_pending_calls(self, exception: Exception) -> None:
        pending, self._pending_calls = self._pending_calls, {}
        for call in pending.values():
            if call.timeout_handle is not None:
                call.timeout_handle.cancel()
                call.timeout_handle = None
            if not call.response.done():
                call.response.set_exception(exception)

    async def _reconnect(self) -> None:
        try:
            await self.close()
            await self.connect()
        # Nothing is awaiting this task, so an exception escaping it would
        # only reach the event loop's "never retrieved" logger:
        except Exception as ex:  # noqa: BLE001
            logger.error(
                f"Could not reconnect to lightsd at {self.url}: {ex}; "
                "call connect() again to retry"
            )


# LightsClient could eventually point to a different but api-compatible class
# someday:
LightsClient = AsyncJSONRPCLightsClient


class _AsyncJSONRPCBatch:
    def __init__(self, client: AsyncJSONRPCLightsClient) -> None:
        self.responses: list[responses.Response] | None = None
        self.exceptions: list[BaseException] | None = None
        self._client = client
        self._batch: list[tuple[_JSONRPCMethod, _JSONRPCCall]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        if exc_type is None:
            await self.execute()

    def append(
        self,
        req: requests.Request,
        timeout: float = AsyncJSONRPCLightsClient.TIMEOUT,
    ) -> None:
        method = _lookup_jsonrpc_method(req=req)
        call = _JSONRPCCall(
            method=method.name, params=req.params, timeout=timeout
        )
        self._batch.append((method, call))

    async def execute(self) -> None:
        pipeline = [call for _method, call in self._batch]
        resp_by_id = await self._client._jsonrpc_execute(pipeline=pipeline)
        self.responses = []
        self.exceptions = []
        for method, call in self._batch:
            raw_resp = resp_by_id[call.id]
            if isinstance(raw_resp, BaseException):
                self.exceptions.append(raw_resp)
            else:
                self.responses.append(method.map_result(raw_resp))


LightsCommandBatch = _AsyncJSONRPCBatch


@dataclasses.dataclass
class _JSONRPCCall:
    method: str
    params: Sequence[Any]
    timeout: float
    id: str = dataclasses.field(default_factory=lambda: str(uuid.uuid4()))
    timeout_handle: asyncio.TimerHandle | None = None

    def __post_init__(self) -> None:
        self.request: dict[str, Any] = {
            "id": self.id,
            "jsonrpc": "2.0",
            "method": self.method,
            "params": self.params,
        }
        self.response: asyncio.Future[Any] = (
            asyncio.get_running_loop().create_future()
        )


def _lookup_jsonrpc_method(req: requests.Request) -> _JSONRPCMethod:
    method = _JSONRPC_API.get(type(req))
    if method is None:
        supported = sorted(cls.__name__ for cls in _JSONRPC_API)
        raise exceptions.LightsClientError(
            "{} is not a request lightsc knows how to send, supported "
            "requests are: {}".format(type(req).__name__, ", ".join(supported))
        )
    return method


async def _cancel_task(task: asyncio.Task[None] | None) -> None:
    if task is None or task is asyncio.current_task():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class _JSONRPCMethod(NamedTuple):
    name: str
    map_result: Callable[[Any], responses.Response]


_JSON_DECODER = json.JSONDecoder()

_JSONRPC_API: dict[type[requests.Request], _JSONRPCMethod] = {
    requests.GetLightState: _JSONRPCMethod(
        name="get_light_state",
        map_result=responses.LightsState.from_result,
    ),
    requests.SetLightFromHSBK: _JSONRPCMethod(
        name="set_light_from_hsbk",
        map_result=responses.Bool.from_result,
    ),
    requests.PowerOn: _JSONRPCMethod(
        name="power_on",
        map_result=responses.Bool.from_result,
    ),
    requests.PowerOff: _JSONRPCMethod(
        name="power_off",
        map_result=responses.Bool.from_result,
    ),
    requests.PowerToggle: _JSONRPCMethod(
        name="power_toggle",
        map_result=responses.Bool.from_result,
    ),
    requests.SetWaveform: _JSONRPCMethod(
        name="set_waveform",
        map_result=responses.Bool.from_result,
    ),
}
