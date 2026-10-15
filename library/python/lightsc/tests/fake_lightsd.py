# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""A lightsd stand-in: a JSON-RPC server on a loopback or unix socket.

The point of serving over a real socket instead of doubling the stream reader
is the framing: this writes its answers back-to-back with no delimiter, the
way lightsd does, so the client's parser is exercised for real.
"""

import asyncio
import contextlib
import json
import pathlib
from collections.abc import AsyncIterator, Callable
from typing import Any

# A reply of None means the request goes unanswered, which is how a test asks
# for a timeout:
Reply = Callable[[dict[str, Any]], dict[str, Any] | None]

READ_SIZE = 8192
ENCODING = "utf-8"


class DropConnection(Exception):
    """Raised by a `Reply` to make the server hang up instead of answering."""


class FakeLightsd:
    def __init__(
        self, reply: Reply, drop_after_replies: int | None = None
    ) -> None:
        self.reply = reply
        self.drop_after_replies = drop_after_replies
        self.url = ""
        self.requests: list[dict[str, Any]] = []
        self.connections = 0
        self.replies = 0
        self._decoder = json.JSONDecoder()

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        # Only the first connection is hung up on: a test that asks for a
        # drop wants to watch the client come back, not to lose the new
        # connection as soon as it has one.
        drop_after = self.drop_after_replies if self.connections == 1 else None
        buf = ""
        try:
            while True:
                chunk = await reader.read(READ_SIZE)
                if not chunk:
                    return
                buf += chunk.decode(encoding=ENCODING)
                buf, hangup = await self._answer(
                    buf=buf, writer=writer, drop_after=drop_after
                )
                if hangup:
                    return
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _answer(
        self,
        buf: str,
        writer: asyncio.StreamWriter,
        drop_after: int | None,
    ) -> tuple[str, bool]:
        offset = 0
        while offset < len(buf):
            try:
                payload, offset = self._decoder.raw_decode(buf, offset)
            except ValueError:
                break
            batch = payload if isinstance(payload, list) else [payload]
            self.requests.extend(batch)
            answers = []
            for request in batch:
                try:
                    answer = self.reply(request)
                except DropConnection:
                    return buf[offset:], True
                if answer is not None:
                    answers.append(answer)
            for answer in answers:
                document = json.dumps(answer)
                writer.write(document.encode(encoding=ENCODING))
            await writer.drain()
            self.replies += len(answers)
            if drop_after is not None and self.replies >= drop_after:
                return buf[offset:], True
        return buf[offset:], False


@contextlib.asynccontextmanager
async def serve(
    reply: Reply,
    path: pathlib.Path | None = None,
    drop_after_replies: int | None = None,
) -> AsyncIterator[FakeLightsd]:
    """Serve on a loopback port, or on `path` when one is given."""

    fake = FakeLightsd(reply=reply, drop_after_replies=drop_after_replies)
    if path is None:
        server = await asyncio.start_server(
            fake.handle, host="127.0.0.1", port=0
        )
        port = server.sockets[0].getsockname()[1]
        fake.url = f"tcp+jsonrpc://127.0.0.1:{port}"
    else:
        server = await asyncio.start_unix_server(fake.handle, path=str(path))
        fake.url = f"unix+jsonrpc://{path}"
    try:
        yield fake
    finally:
        server.close()
        await server.wait_closed()


def ok(request: dict[str, Any], result: Any) -> dict[str, Any]:
    return {"id": request["id"], "jsonrpc": "2.0", "result": result}


def error(request: dict[str, Any], code: int, message: str) -> dict[str, Any]:
    return {
        "id": request["id"],
        "jsonrpc": "2.0",
        "error": {"code": code, "message": message},
    }
