# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Realise a closure, then set the system profile and activate it.

The activation runs in a transient systemd unit, thus the end of the SSH
session does not stop it halfway.
"""

import contextlib
import fcntl
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import config, protocol

SYSTEM_PROFILE = Path("/nix/var/nix/profiles/system")

#: The values are positional parameters, not text in the script: `$1` is
#: `nix-env`, `$2` is the toplevel and `$3` is the action.
_ACTIVATION_SCRIPT = """\
"$1" -p /nix/var/nix/profiles/system --set "$2"
"$2"/bin/switch-to-configuration boot
if [ "$3" = switch ]; then
  "$2"/bin/switch-to-configuration switch
fi
"""

#: The time that the relay continues to read after the unit stopped. The
#: journal can be late.
_RELAY_GRACE_SEC = 1.0


class ActivationError(Exception):
    """The realise or the activation failed."""


class LockError(Exception):
    """The agent cannot take the deployment lock, or another deployment
    still runs.
    """


@contextlib.contextmanager
def locked(cfg: config.Config) -> Iterator[None]:
    """Lock out other deployments on this machine.

    The lock waits for `lock_wait_sec` at most. The lock ends with this
    process, but the activation unit does not, thus `activate` also waits
    for the unit.

    Raises:
        LockError: The agent cannot open the lock file, or another
            deployment did not release the lock in time.
    """
    try:
        fd = os.open(cfg.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as ex:
        raise LockError(
            f"could not open the lock file {cfg.lock_path}: {ex}"
        ) from ex
    try:

        def take() -> bool:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

        if not wait_for(take, cfg.lock_wait_sec, f"{cfg.lock_path}"):
            raise LockError(
                "a deployment is already running on this machine and did "
                f"not finish within {cfg.lock_wait_sec} seconds; try again "
                f"later ({cfg.lock_path} is held)"
            )
        yield
    finally:
        os.close(fd)


#: The interval between two polls, and between two progress lines.
_POLL_SEC = 1.0
_REPORT_EVERY_SEC = 30.0


def wait_for(ready: Callable[[], bool], wait_sec: int, what: str) -> bool:
    """Poll `ready` until it returns True, or until `wait_sec` passed.

    The function writes progress lines to standard error, thus the
    timeout of the caller does not stop a long wait.

    Returns:
        True if `ready` returned True.
    """
    if ready():
        return True
    deadline = time.monotonic() + wait_sec
    sys.stderr.write(
        f"clan-destiny-deploy: waiting up to {wait_sec}s for {what}\n"
    )
    next_report = time.monotonic() + _REPORT_EVERY_SEC
    while time.monotonic() < deadline:
        time.sleep(_POLL_SEC)
        if ready():
            return True
        if time.monotonic() >= next_report:
            sys.stderr.write(f"clan-destiny-deploy: still waiting for {what}\n")
            next_report += _REPORT_EVERY_SEC
    return False


def unit_name(machine: str) -> str:
    """Return the name of the activation unit of `machine`.

    systemd does not start a second unit with the same name, thus two
    activations cannot run at the same time.
    """
    return f"clan-destiny-deploy-{machine}"


def activate(
    cfg: config.Config, toplevel: str, action: protocol.Action
) -> tuple[int, str]:
    """Set the profile, write a boot entry, and switch, in one unit.

    `boot` runs before `switch`, thus a boot entry exists if the switch
    fails. There is no rollback.

    Returns:
        The generation of the system profile, and the contents of
        `nixos-version`.

    Raises:
        LockError: An earlier activation unit did not stop in time.
        ActivationError: The activation failed.
    """
    label = read_generation_label(toplevel)
    unit = unit_name(cfg.machine)
    if not wait_for(lambda: not unit_is_running(unit), cfg.lock_wait_sec, unit):
        raise LockError(
            f"{unit} is still running from an earlier deployment whose "
            f"connection was lost, and did not finish within "
            f"{cfg.lock_wait_sec} seconds; try again later"
        )
    returncode = run_unit(unit, activation_argv(toplevel, action))
    if returncode != 0:
        raise ActivationError(
            f"the activation exited {returncode}; its output is in "
            f"`journalctl -u {unit}`"
        )
    return current_generation(), label


def read_generation_label(toplevel: str) -> str:
    """Return the contents of `<toplevel>/nixos-version`.

    Raises:
        ActivationError: The file does not exist.
    """
    path = Path(toplevel) / "nixos-version"
    if not path.is_file():
        raise ActivationError(
            f"{toplevel} has no nixos-version and is not a system closure"
        )
    return path.read_text().strip()


def activation_argv(toplevel: str, action: protocol.Action) -> list[str]:
    """Return the command of the activation unit.

    The agent finds `nix-env` in its own `PATH`, because the unit does not
    get the environment of the agent.

    Raises:
        ActivationError: `nix-env` is not on the `PATH`.
    """
    nix_env = shutil.which("nix-env")
    if nix_env is None:
        raise ActivationError("nix-env is not on the agent's PATH")
    return [
        "/bin/sh",
        "-euc",
        _ACTIVATION_SCRIPT,
        "clan-destiny-deploy",
        nix_env,
        toplevel,
        str(action),
    ]


def unit_is_running(unit: str) -> bool:
    """Return True if the service `unit` is active."""
    proc = subprocess.run(
        ["systemctl", "is-active", "--quiet", f"{unit}.service"],
        check=False,
    )
    return proc.returncode == 0


def run_unit(unit: str, argv: list[str]) -> int:
    """Run `argv` in the transient service `unit`, and wait for it.

    The journal of the unit goes to standard output while the unit runs.

    Returns:
        The exit status of `systemd-run`.
    """
    env_args = [
        f"--setenv={name}={os.environ[name]}"
        for name in ("LOCALE_ARCHIVE",)
        if name in os.environ
    ]
    since = int(time.time()) - 1
    relay = subprocess.Popen(
        [
            "journalctl",
            f"--unit={unit}.service",
            f"--since=@{since}",
            "--follow",
            "--output=cat",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        run = subprocess.Popen(
            [
                "systemd-run",
                "--wait",
                "--collect",
                "--quiet",
                "--no-ask-password",
                "--service-type=exec",
                f"--unit={unit}",
                *env_args,
                "--",
                *argv,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        _relay_until(relay, run)
        return run.returncode
    finally:
        relay.kill()
        relay.wait()


def _relay_until(
    relay: "subprocess.Popen[bytes]", run: "subprocess.Popen[bytes]"
) -> None:
    """Copy the output of `relay` to standard output until `run` exits.

    If the connection closes, the copy stops, but the function still
    waits for `run`.
    """
    assert relay.stdout is not None
    fd = relay.stdout.fileno()
    os.set_blocking(fd, False)
    relaying = True
    deadline: float | None = None
    while deadline is None or time.monotonic() < deadline:
        if deadline is None and run.poll() is not None:
            deadline = time.monotonic() + _RELAY_GRACE_SEC
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            chunk = None
        if chunk:
            if relaying:
                relaying = write_stdout(chunk)
            continue
        if chunk == b"":
            break
        time.sleep(0.1)
    run.wait()


def write_stdout(chunk: bytes) -> bool:
    """Write to standard output. Return False if the session closed."""
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        return False
    return True


def current_generation() -> int:
    """Return the generation number of the system profile.

    Raises:
        ActivationError: The profile link has an unknown name.
    """
    target = os.readlink(SYSTEM_PROFILE)
    # system-<n>-link
    parts = Path(target).name.split("-")
    if len(parts) < 2 or not parts[1].isdigit():
        raise ActivationError(
            f"could not read a generation number from {target!r}"
        )
    return int(parts[1])


def realise(cfg: config.Config, toplevel: str) -> None:
    """Fetch the closure from the substituters of this machine.

    The command runs as `unprivileged_user`. An untrusted nix client
    cannot disable `require-sigs`, thus the daemon checks the signatures
    too.

    Do not use `preexec_fn` to change the user. It is not safe in a
    process with threads.

    Raises:
        ActivationError: The agent cannot change the user or start
            `nix-store`, or the realise failed.
    """
    cache = cfg.unprivileged_home / ".cache"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cfg.unprivileged_home),
        "XDG_CACHE_HOME": str(cache),
        "TERM": "dumb",
    }
    try:
        # The root keeps the closure until the profile pins it. Without
        # it, a collection can delete the closure during the check.
        # An untrusted client can add an indirect root outside the store.
        link = cfg.unprivileged_home / "deploying"
        argv = [
            "nix-store",
            "--realise",
            "--add-root",
            str(link),
            toplevel,
        ]
        proc = subprocess.run(
            argv,
            cwd=cfg.unprivileged_home,
            stdout=subprocess.DEVNULL,
            check=False,
            user=cfg.unprivileged_user,
            group=cfg.unprivileged_user,
            extra_groups=[],
            env=env,
        )
    except KeyError as ex:
        raise ActivationError(
            f"could not drop to {cfg.unprivileged_user!r} to realise "
            f"{toplevel}: {ex}"
        ) from ex
    except OSError as ex:
        # `subprocess` puts the path of `cwd` or of the program in
        # `filename`. A failed change of the user has no path.
        if isinstance(ex, PermissionError) and ex.filename is None:
            raise ActivationError(
                f"could not drop to {cfg.unprivileged_user!r} to realise "
                f"{toplevel}: {ex}"
            ) from ex
        raise ActivationError(
            f"could not start nix-store to realise {toplevel}: {ex}"
        ) from ex
    if proc.returncode != 0:
        raise ActivationError(
            f"could not realise {toplevel}: nix-store exited "
            f"{proc.returncode}; its output is above"
        )
