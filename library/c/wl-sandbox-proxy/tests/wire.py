# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Wayland wire format, and a blocking client for the tests."""

import socket
import struct
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple, Self

# Wayland uses the byte order of the host.
HEADER = struct.Struct("=II")
UINT = struct.Struct("=I")
SIZE_SHIFT = 16
OPCODE_MASK = 0xFFFF

DISPLAY_ID = 1
DISPLAY_SYNC = 0
DISPLAY_GET_REGISTRY = 1
DISPLAY_ERROR = 0
DISPLAY_DELETE_ID = 1
REGISTRY_BIND = 0
REGISTRY_GLOBAL = 0
REGISTRY_GLOBAL_REMOVE = 1
CALLBACK_DONE = 0

RECEIVE_SIZE = 1 << 16
MAX_FDS_PER_RECEIVE = 253
TIMEOUT = 5.0


class Disconnected(Exception):
    pass


class CompositorError(Exception):
    def __init__(self, *, object_id: int, code: int, description: str) -> None:
        Exception.__init__(
            self, f"error {code} on object {object_id}: {description}"
        )
        self.object_id = object_id
        self.code = code
        self.description = description


class Message(NamedTuple):
    object_id: int
    opcode: int
    payload: bytes

    @classmethod
    def from_args(cls, object_id: int, opcode: int, *args: int | str) -> Self:
        payload = b"".join(cls.encode_arg(each) for each in args)
        return cls(object_id=object_id, opcode=opcode, payload=payload)

    @classmethod
    def split(cls, buffer: bytes) -> tuple[list[Self], bytes]:
        """Return the complete messages in buffer, and the bytes left."""
        messages: list[Self] = []
        offset = 0
        while len(buffer) - offset >= HEADER.size:
            object_id, size_opcode = HEADER.unpack_from(buffer, offset)
            size = size_opcode >> SIZE_SHIFT
            if size < HEADER.size:
                raise ValueError(f"message of {size} bytes in the stream")
            if len(buffer) - offset < size:
                break
            payload = buffer[offset + HEADER.size : offset + size]
            opcode = size_opcode & OPCODE_MASK
            messages.append(cls(object_id, opcode, payload))
            offset += size
        return messages, buffer[offset:]

    @staticmethod
    def encode_arg(value: int | str) -> bytes:
        if isinstance(value, int):
            return UINT.pack(value)
        data = value.encode() + b"\0"
        padding = b"\0" * (-len(data) % 4)
        return UINT.pack(len(data)) + data + padding

    def to_bytes(self) -> bytes:
        size = HEADER.size + len(self.payload)
        size_opcode = size << SIZE_SHIFT | self.opcode
        return HEADER.pack(self.object_id, size_opcode) + self.payload


def raw_header(*, object_id: int, opcode: int, size: int) -> bytes:
    """Return a header with any size, valid or not."""
    return HEADER.pack(object_id, size << SIZE_SHIFT | opcode)


class ArgReader:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.offset = 0

    def uint(self) -> int:
        (value,) = UINT.unpack_from(self.payload, self.offset)
        self.offset += UINT.size
        return int(value)

    def string(self) -> str:
        length = self.uint()
        value = self.payload[self.offset : self.offset + length - 1]
        self.offset += length + -length % 4
        return value.decode()


class Client:
    """A Wayland client that sends raw messages."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buffer = b""
        self.next_id = DISPLAY_ID + 1

    @classmethod
    def connect(cls, *, path: Path) -> Self:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(TIMEOUT)
        sock.connect(str(path))
        return cls(sock)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self.sock.close()

    def new_id(self) -> int:
        new_id = self.next_id
        self.next_id += 1
        return new_id

    def send(self, *messages: Message, fds: Iterable[int] = ()) -> None:
        self.send_bytes(b"".join(each.to_bytes() for each in messages), fds)

    def send_bytes(self, data: bytes, fds: Iterable[int] = ()) -> None:
        fds = list(fds)
        try:
            if fds:
                socket.send_fds(self.sock, [data], fds)
            else:
                self.sock.sendall(data)
        except (BrokenPipeError, ConnectionResetError) as error:
            raise Disconnected(str(error)) from error

    def roundtrip(
        self, *messages: Message, fds: Iterable[int] = ()
    ) -> list[Message]:
        """Send messages and a sync, return the events until its done."""
        callback_id = self.new_id()
        sync = Message.from_args(DISPLAY_ID, DISPLAY_SYNC, callback_id)
        self.send(*messages, sync, fds=fds)
        return self.receive_until_done(callback_id=callback_id)

    def receive_until_done(self, *, callback_id: int) -> list[Message]:
        received: list[Message] = []
        while True:
            messages, self.buffer = Message.split(self.buffer + self.receive())
            for message in messages:
                raise_for_error(message)
                done = (callback_id, CALLBACK_DONE)
                if (message.object_id, message.opcode) == done:
                    return received
                received.append(message)

    def receive(self) -> bytes:
        try:
            data = self.sock.recv(RECEIVE_SIZE)
        except ConnectionResetError as error:
            raise Disconnected(str(error)) from error
        if not data:
            raise Disconnected("end of stream")
        return data

    def get_registry(self) -> tuple[int, dict[int, str]]:
        """Return a new registry and the globals it shows."""
        registry_id = self.new_id()
        get_registry = Message.from_args(
            DISPLAY_ID, DISPLAY_GET_REGISTRY, registry_id
        )
        events = self.roundtrip(get_registry)
        return registry_id, globals_of(events, registry_id=registry_id)


def globals_of(
    events: Iterable[Message], *, registry_id: int
) -> dict[int, str]:
    """Return the name and interface of each global shown by a registry."""
    shown: dict[int, str] = {}
    for event in events:
        if (event.object_id, event.opcode) != (registry_id, REGISTRY_GLOBAL):
            continue
        args = ArgReader(event.payload)
        name = args.uint()
        shown[name] = args.string()
    return shown


def bind_message(
    *, registry_id: int, name: int, interface: str, new_id: int
) -> Message:
    version = 1
    return Message.from_args(
        registry_id, REGISTRY_BIND, name, interface, version, new_id
    )


def raise_for_error(message: Message) -> None:
    if (message.object_id, message.opcode) != (DISPLAY_ID, DISPLAY_ERROR):
        return
    args = ArgReader(message.payload)
    object_id = args.uint()
    code = args.uint()
    raise CompositorError(
        object_id=object_id, code=code, description=args.string()
    )
