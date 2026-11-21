# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import contextlib
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import conftest
import fake_compositor
import pytest
import wire

SHOWN = {each.name: each.interface for each in fake_compositor.SHOWN_GLOBALS}
COMPOSITOR = fake_compositor.SHOWN_GLOBALS[0]
FAKE_INPUT = fake_compositor.HIDDEN_GLOBALS[0]
UNKNOWN_NAME = 42

# Keep in sync with wl-sandbox-proxy.c.
MAX_QUEUED_FDS = 1024
DRAIN_TIMEOUT = 1.0

FLOOD_EVENT_SIZE = 12
# More events than the proxy buffers (OUTPUT_HIGH_WATER is 1 MiB), and fewer.
FLOOD_ABOVE_HIGH_WATER = 3 * 1024 * 1024 // FLOOD_EVENT_SIZE
FLOOD_BELOW_HIGH_WATER = 900 * 1024 // FLOOD_EVENT_SIZE
SMALL_RECEIVE_BUFFER = 4096
# The compositor closes when its flood times out.
FLOOD_SETTLE_TIME = fake_compositor.FLOOD_SEND_TIMEOUT + 0.5
CPU_MEASURE_TIME = 1.0
# A loop that waits on poll uses close to no CPU, a busy loop uses all of one.
MAX_CPU_SHARE = 0.1
CLIENT_COUNT_TIMEOUT = 3.0
COMMAND_TIMEOUT = 10.0
PRIVATE_DIR_PATTERN = "wl-sandbox-proxy.*"
STOP_REPORT = "the process that started the proxy exited"
# Starts the command in its arguments, writes a line when the command started,
# then exits when its stdin closes. With --fork, it waits for the command to
# return, like a shell script.
PARENT_SCRIPT = """
import subprocess
import sys

command = sys.argv[1:]
if "--fork" in command:
    subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True
    )
else:
    subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL
    )
print("started", flush=True)
sys.stdin.read()
"""


def test_shows_only_allowed_globals(proxy: conftest.ProxyProcess) -> None:
    with wire.Client.connect(path=proxy.socket_path) as client:
        _, shown = client.get_registry()
    assert shown == SHOWN


def test_binds_a_shown_global(
    proxy: conftest.ProxyProcess,
    compositor: fake_compositor.FakeCompositor,
) -> None:
    with wire.Client.connect(path=proxy.socket_path) as client:
        registry_id, _ = client.get_registry()
        bind = wire.bind_message(
            registry_id=registry_id,
            name=COMPOSITOR.name,
            interface=COMPOSITOR.interface,
            new_id=client.new_id(),
        )
        client.roundtrip(bind)
    expected = fake_compositor.Bind(
        name=COMPOSITOR.name, interface=COMPOSITOR.interface
    )
    assert compositor.binds == [expected]


class RefusedBind(NamedTuple):
    name: int
    interface: str


_REFUSED_BINDS: dict[str, RefusedBind] = {
    "hidden-global": RefusedBind(
        name=FAKE_INPUT.name, interface=FAKE_INPUT.interface
    ),
    "name-never-shown": RefusedBind(
        name=UNKNOWN_NAME, interface=COMPOSITOR.interface
    ),
    "shown-name-other-interface": RefusedBind(
        name=COMPOSITOR.name, interface=FAKE_INPUT.interface
    ),
}


@pytest.mark.parametrize(
    "name, interface", tuple(_REFUSED_BINDS.values()), ids=tuple(_REFUSED_BINDS)
)
def test_refuses_a_bind(
    proxy: conftest.ProxyProcess,
    compositor: fake_compositor.FakeCompositor,
    name: int,
    interface: str,
) -> None:
    with wire.Client.connect(path=proxy.socket_path) as client:
        registry_id, _ = client.get_registry()
        bind = wire.bind_message(
            registry_id=registry_id,
            name=name,
            interface=interface,
            new_id=client.new_id(),
        )
        with pytest.raises(wire.Disconnected):
            client.roundtrip(bind)
    assert compositor.binds == []


def test_filters_a_registry_that_reuses_an_id(
    proxy: conftest.ProxyProcess,
    compositor: fake_compositor.FakeCompositor,
) -> None:
    """The delete_id of a destroyed object comes after a new registry with
    the same id: the proxy must still filter that registry."""
    with wire.Client.connect(path=proxy.socket_path) as client:
        client.get_registry()
        reused_id = client.new_id()
        destroy = wire.Message.from_args(reused_id, fake_compositor.DESTROY)
        get_registry = wire.Message.from_args(
            wire.DISPLAY_ID, wire.DISPLAY_GET_REGISTRY, reused_id
        )
        events = client.roundtrip(destroy, get_registry)
        shown = wire.globals_of(events, registry_id=reused_id)
        bind = wire.bind_message(
            registry_id=reused_id,
            name=FAKE_INPUT.name,
            interface=FAKE_INPUT.interface,
            new_id=client.new_id(),
        )
        with pytest.raises(wire.Disconnected):
            client.roundtrip(bind)
    assert shown == SHOWN
    assert compositor.binds == []


_INVALID_SIZES: dict[str, int] = {
    "zero": 0,
    "smaller-than-header": 4,
    "not-aligned": 10,
}


@pytest.mark.parametrize(
    "size", tuple(_INVALID_SIZES.values()), ids=tuple(_INVALID_SIZES)
)
def test_disconnects_on_invalid_message_size(
    proxy: conftest.ProxyProcess, size: int
) -> None:
    header = wire.raw_header(
        object_id=wire.DISPLAY_ID, opcode=wire.DISPLAY_SYNC, size=size
    )
    body = bytes(wire.HEADER.size)
    with wire.Client.connect(path=proxy.socket_path) as client:
        client.send_bytes(header + body)
        with pytest.raises(wire.Disconnected):
            client.receive()


@pytest.fixture
def pipe_fd() -> Iterator[int]:
    read_end, write_end = os.pipe()
    yield read_end
    os.close(read_end)
    os.close(write_end)


def test_forwards_fds(
    proxy: conftest.ProxyProcess,
    compositor: fake_compositor.FakeCompositor,
    pipe_fd: int,
) -> None:
    # More than the 28 fds that libwayland takes with each recvmsg. Each
    # group of 28 fds needs 4 bytes: get_registry and sync have enough.
    fd_count = 100
    with wire.Client.connect(path=proxy.socket_path) as client:
        get_registry = wire.Message.from_args(
            wire.DISPLAY_ID, wire.DISPLAY_GET_REGISTRY, client.new_id()
        )
        client.roundtrip(get_registry, fds=[pipe_fd] * fd_count)
    assert compositor.received_fds == fd_count


def test_disconnects_when_too_many_fds_wait(
    proxy: conftest.ProxyProcess, pipe_fd: int
) -> None:
    # Each send has one byte, thus the fds wait for the rest of a message.
    sends = MAX_QUEUED_FDS // wire.MAX_FDS_PER_RECEIVE + 1
    fds = [pipe_fd] * wire.MAX_FDS_PER_RECEIVE
    with (
        wire.Client.connect(path=proxy.socket_path) as client,
        pytest.raises(wire.Disconnected),
    ):
        for _ in range(sends):
            client.send_bytes(b"\0", fds=fds)
        client.receive()
    assert f"more than {MAX_QUEUED_FDS} file descriptors" in proxy.stderr()


def test_gives_the_protocol_error_to_the_client(
    proxy: conftest.ProxyProcess,
) -> None:
    make_error = wire.Message.from_args(
        fake_compositor.ERROR_OBJECT_ID, fake_compositor.CONTROL_OPCODE
    )
    with (
        wire.Client.connect(path=proxy.socket_path) as client,
        pytest.raises(wire.CompositorError) as raised,
    ):
        client.roundtrip(make_error)
    assert raised.value.description == fake_compositor.ERROR_DESCRIPTION


def cpu_ticks(pid: int) -> int:
    stat = Path(f"/proc/{pid}/stat").read_text()
    # utime and stime are the fields 14 and 15, that is 12 and 13 after the
    # command name.
    fields = stat.rpartition(")")[2].split()
    return int(fields[11]) + int(fields[12])


@contextlib.contextmanager
def slow_client(path: Path) -> Iterator[wire.Client]:
    """A client that reads nothing, with a small receive buffer."""
    with wire.Client.connect(path=path) as client:
        client.sock.setsockopt(
            socket.SOL_SOCKET, socket.SO_RCVBUF, SMALL_RECEIVE_BUFFER
        )
        yield client


def test_a_client_that_does_not_read_costs_no_cpu(
    proxy: conftest.ProxyProcess,
) -> None:
    flood = wire.Message.from_args(
        fake_compositor.FLOOD_OBJECT_ID,
        fake_compositor.CONTROL_OPCODE,
        FLOOD_ABOVE_HIGH_WATER,
    )
    with slow_client(proxy.socket_path) as client:
        client.send(flood)
        proxy.wait_for_client_count(1, timeout=CLIENT_COUNT_TIMEOUT)
        (pid,) = proxy.client_pids()
        time.sleep(FLOOD_SETTLE_TIME)
        before = cpu_ticks(pid)
        time.sleep(CPU_MEASURE_TIME)
        used = cpu_ticks(pid) - before
    limit = os.sysconf("SC_CLK_TCK") * CPU_MEASURE_TIME * MAX_CPU_SHARE
    assert used < limit


def test_stops_a_client_that_does_not_read_the_last_events(
    proxy: conftest.ProxyProcess,
) -> None:
    flood = wire.Message.from_args(
        fake_compositor.FLOOD_OBJECT_ID,
        fake_compositor.CONTROL_OPCODE,
        FLOOD_BELOW_HIGH_WATER,
    )
    with slow_client(proxy.socket_path) as client:
        client.roundtrip()
        proxy.wait_for_client_count(1, timeout=CLIENT_COUNT_TIMEOUT)
        client.send(flood)
        timeout = DRAIN_TIMEOUT + CLIENT_COUNT_TIMEOUT
        proxy.wait_for_client_count(0, timeout=timeout)


def test_refuses_clients_beyond_the_limit(
    start_proxy: conftest.StartProxy,
) -> None:
    max_clients = 2
    proxy = start_proxy(extra_args=("--max-clients", str(max_clients)))
    with contextlib.ExitStack() as stack:
        connected = [
            stack.enter_context(wire.Client.connect(path=proxy.socket_path))
            for _ in range(max_clients)
        ]
        for client in connected:
            client.roundtrip()
        with (
            wire.Client.connect(path=proxy.socket_path) as refused,
            pytest.raises(wire.Disconnected),
        ):
            refused.roundtrip()
        connected[0].close()
        proxy.wait_for_client_count(
            max_clients - 1, timeout=CLIENT_COUNT_TIMEOUT
        )
        with wire.Client.connect(path=proxy.socket_path) as client:
            client.roundtrip()
    assert f"the limit is {max_clients}" in proxy.stderr()


def test_ignores_wayland_socket(start_proxy: conftest.StartProxy) -> None:
    unused_fd = "1000"
    proxy = start_proxy(environment={"WAYLAND_SOCKET": unused_fd})
    with wire.Client.connect(path=proxy.socket_path) as client:
        client.roundtrip()


def test_keeps_serving_while_the_parent_runs(
    start_proxy: conftest.StartProxy,
) -> None:
    proxy = start_proxy(extra_args=("--die-with-parent",))
    for _ in range(2):
        with wire.Client.connect(path=proxy.socket_path) as client:
            client.roundtrip()
    assert proxy.process.poll() is None


_DIE_WITH_PARENT_ARGS: dict[str, tuple[str, ...]] = {
    "fork": ("--fork", "--die-with-parent"),
    "foreground": ("--die-with-parent",),
}


@pytest.mark.parametrize(
    "args",
    tuple(_DIE_WITH_PARENT_ARGS.values()),
    ids=tuple(_DIE_WITH_PARENT_ARGS),
)
def test_stops_when_the_parent_exits(
    proxy_binary: Path,
    runtime_dir: Path,
    compositor: fake_compositor.FakeCompositor,
    args: tuple[str, ...],
) -> None:
    socket_path = runtime_dir / conftest.PROXY_SOCKET_NAME
    stderr_path = runtime_dir / conftest.STDERR_NAME
    proxy_command = (
        str(proxy_binary),
        "--listen",
        str(socket_path),
        "--app-id",
        "test",
        "--verbose",
        *conftest.allow_args(fake_compositor.SHOWN_GLOBALS),
        *args,
    )
    environment = conftest.proxy_environment(
        runtime_dir=runtime_dir, extra=None
    )
    with (
        stderr_path.open("wb") as stderr,
        subprocess.Popen(
            (sys.executable, "-I", "-c", PARENT_SCRIPT, *proxy_command),
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        ) as parent,
    ):
        assert parent.stdin is not None and parent.stdout is not None
        # The stderr of the parent is the stderr of the proxy.
        started = conftest.ProxyProcess(
            process=parent, socket_path=socket_path, stderr_path=stderr_path
        )
        parent.stdout.readline()
        started.wait_for_socket()
        (pid,) = proxy_pids(binary=proxy_binary, socket_path=socket_path)
        assert len(list(runtime_dir.glob(PRIVATE_DIR_PATTERN))) == 1
        with wire.Client.connect(path=socket_path) as client:
            client.roundtrip()
        parent.stdin.close()
        parent.wait(timeout=conftest.STOP_TIMEOUT)
    wait_for_stop(pid=pid, socket_path=socket_path, runtime_dir=runtime_dir)
    started.stop()
    assert STOP_REPORT in started.stderr()


def proxy_pids(*, binary: Path, socket_path: Path) -> list[int]:
    """Return the running proxies that listen on socket_path."""
    command_start = [os.fsencode(binary), b"--listen", os.fsencode(socket_path)]
    pids = []
    for each in Path("/proc").iterdir():
        if not each.name.isdigit():
            continue
        try:
            argv = (each / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argv[: len(command_start)] == command_start:
            pids.append(int(each.name))
    return pids


def wait_for_stop(*, pid: int, socket_path: Path, runtime_dir: Path) -> None:
    deadline = time.monotonic() + conftest.STOP_TIMEOUT
    while True:
        private_dirs = list(runtime_dir.glob(PRIVATE_DIR_PATTERN))
        if has_exited(pid) and not socket_path.exists() and not private_dirs:
            return
        if time.monotonic() > deadline:
            pytest.fail(
                f"the proxy {pid} did not stop and remove {socket_path} and "
                f"{private_dirs} within {conftest.STOP_TIMEOUT} s"
            )
        time.sleep(conftest.POLL_INTERVAL)


def has_exited(pid: int) -> bool:
    """Return True when the process is gone or is a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    # The read gives ESRCH when the process is reaped after the open.
    except (FileNotFoundError, ProcessLookupError):
        return True
    # The state is the first field after the command name.
    return stat.rpartition(")")[2].split()[0] == "Z"


def run_proxy(
    *, binary: Path, runtime_dir: Path, args: tuple[str, ...]
) -> subprocess.CompletedProcess[bytes]:
    socket_path = runtime_dir / conftest.PROXY_SOCKET_NAME
    environment = conftest.proxy_environment(
        runtime_dir=runtime_dir, extra=None
    )
    return subprocess.run(
        (str(binary), "--listen", str(socket_path), *args),
        env=environment,
        capture_output=True,
        check=False,
        timeout=COMMAND_TIMEOUT,
    )


def test_fails_without_security_context(
    proxy_binary: Path, runtime_dir: Path
) -> None:
    with fake_compositor.FakeCompositor.start(
        path=runtime_dir / conftest.DISPLAY_NAME,
        offers_security_context=False,
    ):
        completed = run_proxy(
            binary=proxy_binary,
            runtime_dir=runtime_dir,
            args=("--app-id", "test", "--allow", COMPOSITOR.interface),
        )
    assert completed.returncode != 0
    assert b"does not offer wp_security_context_manager_v1" in (
        completed.stderr
    )
    assert not (runtime_dir / conftest.PROXY_SOCKET_NAME).exists()


_INVALID_MAX_CLIENTS: dict[str, str] = {
    "zero": "0",
    "negative": "-1",
    "not-a-number": "many",
    "trailing-text": "2x",
}


@pytest.mark.parametrize(
    "value",
    tuple(_INVALID_MAX_CLIENTS.values()),
    ids=tuple(_INVALID_MAX_CLIENTS),
)
def test_refuses_an_invalid_max_clients(
    proxy_binary: Path, runtime_dir: Path, value: str
) -> None:
    completed = run_proxy(
        binary=proxy_binary,
        runtime_dir=runtime_dir,
        args=(
            "--app-id",
            "test",
            "--allow",
            COMPOSITOR.interface,
            "--max-clients",
            value,
        ),
    )
    assert completed.returncode != 0
    assert f"--max-clients {value} is not valid".encode() in completed.stderr
