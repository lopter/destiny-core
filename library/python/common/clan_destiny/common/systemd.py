# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Socket servers that use a listening socket from systemd.

The servers find their socket by its `FileDescriptorName=`.
"""

import socket
import socketserver
from typing import cast

# The mypy configuration ignores the missing stubs of python-systemd. The
# error code changes when the module is not installed, thus an inline
# comment is not correct in all environments.
import systemd.daemon


class UnixStreamServer(socketserver.BaseServer):
    """Serve one `AF_UNIX` stream socket that systemd passed.

    Args:
        socket_name: The `FileDescriptorName=` of the socket.
        RequestHandlerClass: The handler of each connection.

    Raises:
        ValueError: systemd did not pass a socket with this name. The
            message gives the names that systemd passed.
    """

    #: The socket that systemd passed.
    _socket: socket.socket

    def __init__(
        self,
        socket_name: str,
        RequestHandlerClass: type[socketserver.BaseRequestHandler],
    ) -> None:
        received: list[str] = []
        fds: dict[int, str] = systemd.daemon.listen_fds_with_names()
        for fd, name in fds.items():
            if name == socket_name:
                socketserver.BaseServer.__init__(
                    self, socket_name, RequestHandlerClass
                )
                self._socket = socket.socket(fileno=fd)
                return
            received.append(name)
        raise ValueError(
            f"Could not find {socket_name} in the sockets received from "
            f"systemd (got `{', '.join(received) or 'nothing'}`)"
        )

    def server_close(self) -> None:
        self._socket.close()

    def fileno(self) -> int:
        return self._socket.fileno()

    def get_request(self) -> tuple[socket.socket, str]:
        return self._socket.accept()

    # The type of `request` comes from `socketserver.BaseServer`, which
    # also serves datagrams. This server accepts connections, thus each
    # request is a socket.
    def shutdown_request(
        self, request: socket.socket | tuple[bytes, socket.socket]
    ) -> None:
        connection = cast(socket.socket, request)
        try:
            # `close` only releases the socket, and the peer waits for the
            # garbage collector. Thus shut down the socket first.
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass  # Some platforms raise ENOTCONN here.
        self.close_request(connection)

    def close_request(
        self, request: socket.socket | tuple[bytes, socket.socket]
    ) -> None:
        cast(socket.socket, request).close()


class ThreadingUnixStreamServer(socketserver.ThreadingMixIn, UnixStreamServer):
    """Serve each request in its own daemon thread.

    `ThreadingMixIn` must be first in the bases. If not, the server
    serves each request in the thread that accepts it. Without
    `daemon_threads`, `server_close` waits for the longest request.
    """

    daemon_threads = True
