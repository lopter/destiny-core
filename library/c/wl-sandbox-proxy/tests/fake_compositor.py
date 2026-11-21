# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Fake Wayland compositor for the tests of wl-sandbox-proxy.

It offers wp_security_context_manager_v1 to the connection of the proxy, and
accepts the clients of the proxy on the socket that create_listener gives.
"""

import contextlib
import os
import socket
import threading
from pathlib import Path
from typing import NamedTuple, Self

import wire


class Global(NamedTuple):
    name: int
    interface: str
    version: int

    def to_message(self, *, registry_id: int) -> wire.Message:
        return wire.Message.from_args(
            registry_id,
            wire.REGISTRY_GLOBAL,
            self.name,
            self.interface,
            self.version,
        )


class Bind(NamedTuple):
    name: int
    interface: str

    @classmethod
    def from_message(cls, message: wire.Message) -> Self:
        args = wire.ArgReader(message.payload)
        name = args.uint()
        return cls(name=name, interface=args.string())


SHOWN_GLOBALS = (
    Global(name=1, interface="wl_compositor", version=6),
    Global(name=2, interface="wl_shm", version=1),
    Global(name=5, interface="wl_seat", version=9),
)
HIDDEN_GLOBALS = (
    Global(name=3, interface="org_kde_kwin_fake_input", version=5),
    Global(name=4, interface="zwlr_layer_shell_v1", version=4),
    Global(name=6, interface="ext_data_control_manager_v1", version=1),
)
SECURITY_CONTEXT_MANAGER = Global(
    name=100, interface="wp_security_context_manager_v1", version=1
)
MANAGER_CREATE_LISTENER = 1
DESTROY = 0

# Opcode of the requests on the objects below.
CONTROL_OPCODE = 0
# A request on this object makes the compositor send the number of events in
# its argument, then close.
FLOOD_OBJECT_ID = 999
FLOOD_EVENT_OBJECT_ID = 50
FLOOD_SEND_TIMEOUT = 2.0
# A request on this object makes the compositor send wl_display.error, then
# close.
ERROR_OBJECT_ID = 997
ERROR_CODE = 1
ERROR_DESCRIPTION = "error for the tests"


class FakeCompositor:
    def __init__(self, *, path: Path, offers_security_context: bool) -> None:
        self.path = path
        self.offers_security_context = offers_security_context
        self.lock = threading.Lock()
        self.binds: list[Bind] = []
        self.received_fds = 0
        self.sockets: list[socket.socket] = []
        self.kept_fds: list[int] = []
        self.listener = self.listen(path=path)

    @classmethod
    def start(cls, *, path: Path, offers_security_context: bool) -> Self:
        compositor = cls(
            path=path, offers_security_context=offers_security_context
        )
        compositor.serve(listener=compositor.listener, setup=True)
        return compositor

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def listen(self, *, path: Path) -> socket.socket:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen()
        return listener

    def serve(self, *, listener: socket.socket, setup: bool) -> None:
        """Accept connections on listener in a thread.

        setup is True for the connection of the proxy that creates the
        security context, and False for the connections of its clients.
        """
        with self.lock:
            self.sockets.append(listener)
        thread = threading.Thread(
            target=self.accept_loop, args=(listener, setup), daemon=True
        )
        thread.start()

    def accept_loop(self, listener: socket.socket, setup: bool) -> None:
        while True:
            try:
                sock, _ = listener.accept()
            except OSError:
                return
            with self.lock:
                self.sockets.append(sock)
            connection = Connection(compositor=self, sock=sock, setup=setup)
            thread = threading.Thread(target=connection.run, daemon=True)
            thread.start()

    def record_bind(self, bind: Bind) -> None:
        with self.lock:
            self.binds.append(bind)

    def record_fds(self, count: int) -> None:
        with self.lock:
            self.received_fds += count

    def keep_fd(self, fd: int) -> None:
        with self.lock:
            self.kept_fds.append(fd)

    def stop(self) -> None:
        with self.lock:
            sockets, self.sockets = self.sockets, []
            kept_fds, self.kept_fds = self.kept_fds, []
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        for fd in kept_fds:
            os.close(fd)
        self.path.unlink(missing_ok=True)


class Connection:
    def __init__(
        self, *, compositor: FakeCompositor, sock: socket.socket, setup: bool
    ) -> None:
        self.compositor = compositor
        self.sock = sock
        self.setup = setup
        self.buffer = b""
        self.fds: list[int] = []
        self.registries: set[int] = set()
        self.manager_id: int | None = None
        self.serial = 0

    def run(self) -> None:
        try:
            while self.receive():
                pass
        except OSError:
            pass
        finally:
            for fd in self.fds:
                os.close(fd)
            self.sock.close()

    def receive(self) -> bool:
        """Return False when the connection ends."""
        data, fds, _, _ = socket.recv_fds(
            self.sock, wire.RECEIVE_SIZE, wire.MAX_FDS_PER_RECEIVE
        )
        if self.setup:
            self.fds.extend(fds)
        else:
            self.compositor.record_fds(len(fds))
            for fd in fds:
                os.close(fd)
        if not data:
            return False
        messages, self.buffer = wire.Message.split(self.buffer + data)
        return all(self.handle(each) for each in messages)

    def handle(self, message: wire.Message) -> bool:
        """Return False to close the connection."""
        request = (message.object_id, message.opcode)
        if request == (wire.DISPLAY_ID, wire.DISPLAY_GET_REGISTRY):
            self.announce_globals(wire.ArgReader(message.payload).uint())
        elif request == (wire.DISPLAY_ID, wire.DISPLAY_SYNC):
            self.answer_sync(wire.ArgReader(message.payload).uint())
        elif (
            message.object_id in self.registries
            and message.opcode == wire.REGISTRY_BIND
        ):
            self.bind(message)
        elif request == (self.manager_id, MANAGER_CREATE_LISTENER):
            self.create_listener()
        elif message.object_id == FLOOD_OBJECT_ID:
            self.flood(wire.ArgReader(message.payload).uint())
            return False
        elif message.object_id == ERROR_OBJECT_ID:
            self.send_error()
            return False
        elif message.opcode == DESTROY:
            delete_id = wire.Message.from_args(
                wire.DISPLAY_ID, wire.DISPLAY_DELETE_ID, message.object_id
            )
            self.sock.sendall(delete_id.to_bytes())
        return True

    def announce_globals(self, registry_id: int) -> None:
        self.registries.add(registry_id)
        if self.setup:
            shown: tuple[Global, ...] = ()
            if self.compositor.offers_security_context:
                shown = (SECURITY_CONTEXT_MANAGER,)
        else:
            shown = SHOWN_GLOBALS + HIDDEN_GLOBALS
        self.sock.sendall(
            b"".join(
                each.to_message(registry_id=registry_id).to_bytes()
                for each in shown
            )
        )

    def answer_sync(self, callback_id: int) -> None:
        self.serial += 1
        done = wire.Message.from_args(
            callback_id, wire.CALLBACK_DONE, self.serial
        )
        delete_id = wire.Message.from_args(
            wire.DISPLAY_ID, wire.DISPLAY_DELETE_ID, callback_id
        )
        self.sock.sendall(done.to_bytes() + delete_id.to_bytes())

    def bind(self, message: wire.Message) -> None:
        bind = Bind.from_message(message)
        if not self.setup:
            self.compositor.record_bind(bind)
            return
        if bind.name == SECURITY_CONTEXT_MANAGER.name:
            args = wire.ArgReader(message.payload)
            args.uint()
            args.string()
            args.uint()
            self.manager_id = args.uint()

    def create_listener(self) -> None:
        # The listener and the close fd are the two oldest fds received.
        listen_fd, close_fd = self.fds[:2]
        del self.fds[:2]
        self.compositor.keep_fd(close_fd)
        listener = socket.socket(fileno=listen_fd)
        self.compositor.serve(listener=listener, setup=False)

    def flood(self, count: int) -> None:
        event = wire.Message.from_args(FLOOD_EVENT_OBJECT_ID, 0, 0)
        self.sock.settimeout(FLOOD_SEND_TIMEOUT)
        with contextlib.suppress(OSError):
            self.sock.sendall(event.to_bytes() * count)

    def send_error(self) -> None:
        error = wire.Message.from_args(
            wire.DISPLAY_ID,
            wire.DISPLAY_ERROR,
            ERROR_OBJECT_ID,
            ERROR_CODE,
            ERROR_DESCRIPTION,
        )
        self.sock.sendall(error.to_bytes())
