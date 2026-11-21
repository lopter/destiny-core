# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Protocol, Self

import fake_compositor
import pytest

DISPLAY_NAME = "wayland-test"
PROXY_SOCKET_NAME = "proxy"
STDERR_NAME = "proxy.stderr"
START_TIMEOUT = 5.0
STOP_TIMEOUT = 5.0
POLL_INTERVAL = 0.05
# Lines that AddressSanitizer and UndefinedBehaviorSanitizer write.
SANITIZER_MARKERS = ("ERROR: AddressSanitizer", "ERROR: LeakSanitizer")
UBSAN_MARKER = "runtime error:"


class ProxyProcess:
    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        socket_path: Path,
        stderr_path: Path,
    ) -> None:
        self.process = process
        self.socket_path = socket_path
        self.stderr_path = stderr_path

    @classmethod
    def start(
        cls,
        *,
        binary: Path,
        runtime_dir: Path,
        args: Sequence[str],
        environment: Mapping[str, str],
    ) -> Self:
        socket_path = runtime_dir / PROXY_SOCKET_NAME
        stderr_path = runtime_dir / STDERR_NAME
        command = (str(binary), "--listen", str(socket_path), *args)
        with stderr_path.open("wb") as stderr:
            process = subprocess.Popen(command, env=environment, stderr=stderr)
        proxy = cls(
            process=process, socket_path=socket_path, stderr_path=stderr_path
        )
        proxy.wait_for_socket()
        return proxy

    def wait_for_socket(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while not self.socket_path.is_socket():
            if self.process.poll() is not None:
                pytest.fail(
                    f"the proxy exited with {self.process.returncode} "
                    f"before it created its socket: {self.stderr()}"
                )
            if time.monotonic() > deadline:
                pytest.fail(
                    f"the proxy did not create {self.socket_path} within "
                    f"{START_TIMEOUT} s: {self.stderr()}"
                )
            time.sleep(POLL_INTERVAL)

    def stderr(self) -> str:
        return self.stderr_path.read_text(errors="replace")

    def client_pids(self) -> list[int]:
        """Return the processes that serve a client."""
        pid = self.process.pid
        children = Path(f"/proc/{pid}/task/{pid}/children")
        return [int(each) for each in children.read_text().split()]

    def wait_for_client_count(self, count: int, *, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while len(self.client_pids()) != count:
            if time.monotonic() > deadline:
                pytest.fail(
                    f"the proxy serves {len(self.client_pids())} clients "
                    f"after {timeout} s, expected {count}"
                )
            time.sleep(POLL_INTERVAL)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        returncode = self.process.wait(timeout=STOP_TIMEOUT)
        stderr = self.stderr()
        reports = [
            line
            for line in stderr.splitlines()
            if any(marker in line for marker in SANITIZER_MARKERS)
            or UBSAN_MARKER in line
        ]
        assert not reports, f"sanitizer reports from the proxy:\n{stderr}"
        assert returncode == 0, f"the proxy exited with {returncode}:\n{stderr}"


class StartProxy(Protocol):
    def __call__(
        self,
        *,
        extra_args: Sequence[str] = (),
        environment: Mapping[str, str] | None = None,
    ) -> ProxyProcess: ...


def allow_args(
    globals_: Sequence[fake_compositor.Global],
) -> tuple[str, ...]:
    return tuple(
        arg for each in globals_ for arg in ("--allow", each.interface)
    )


def proxy_environment(
    *, runtime_dir: Path, extra: Mapping[str, str] | None
) -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("WAYLAND_SOCKET", None)
    environment["XDG_RUNTIME_DIR"] = str(runtime_dir)
    environment["WAYLAND_DISPLAY"] = DISPLAY_NAME
    environment.update(extra or {})
    return environment


@pytest.fixture
def proxy_binary() -> Path:
    value = os.environ.get("WL_SANDBOX_PROXY")
    if not value:
        pytest.fail(
            "WL_SANDBOX_PROXY is not set, it must give the path of the "
            "wl-sandbox-proxy to test, `make check` sets it"
        )
    return Path(value)


@pytest.fixture
def runtime_dir() -> Iterator[Path]:
    # pytest's tmp_path can be too long for a socket path (108 bytes).
    path = Path(tempfile.mkdtemp(prefix="wsp-"))
    yield path
    shutil.rmtree(path)


@pytest.fixture
def compositor(
    runtime_dir: Path,
) -> Iterator[fake_compositor.FakeCompositor]:
    with fake_compositor.FakeCompositor.start(
        path=runtime_dir / DISPLAY_NAME, offers_security_context=True
    ) as compositor:
        yield compositor


@pytest.fixture
def start_proxy(
    proxy_binary: Path,
    runtime_dir: Path,
    compositor: fake_compositor.FakeCompositor,
) -> Iterator[StartProxy]:
    started: list[ProxyProcess] = []

    def start(
        *,
        extra_args: Sequence[str] = (),
        environment: Mapping[str, str] | None = None,
    ) -> ProxyProcess:
        args = (
            "--app-id",
            "test",
            "--verbose",
            *allow_args(fake_compositor.SHOWN_GLOBALS),
            *extra_args,
        )
        proxy = ProxyProcess.start(
            binary=proxy_binary,
            runtime_dir=runtime_dir,
            args=args,
            environment=proxy_environment(
                runtime_dir=runtime_dir, extra=environment
            ),
        )
        started.append(proxy)
        return proxy

    yield start
    for proxy in started:
        proxy.stop()


@pytest.fixture
def proxy(start_proxy: StartProxy) -> ProxyProcess:
    return start_proxy()
