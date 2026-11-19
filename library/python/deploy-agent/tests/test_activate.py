# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the deployment lock and for the command of the activation
unit.
"""

import contextlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.deploy_agent import activate, config, protocol

from . import fixtures

DATA = Path(__file__).parent / "data"


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    return _config_with_lock_path(tmp_path / "lock")


def test_locked_refuses_a_second_holder_after_its_wait(
    cfg: config.Config,
) -> None:
    """A second process waits for the lock, then gets a `LockError`.

    The test uses a second process, as two SSH sessions do.
    """
    with activate.locked(cfg):
        probe = subprocess.run(
            [sys.executable, "-c", _TAKE_THE_LOCK, str(cfg.lock_path), "1"],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
    assert probe.returncode != 0
    assert "waiting up to 1s" in probe.stderr
    assert "did not finish within 1 seconds" in probe.stderr


def test_locked_goes_ahead_once_the_holder_lets_go(
    tmp_path: Path,
) -> None:
    """A second process gets the lock when the first one releases it."""
    cfg = _config_with_lock_path(tmp_path / "lock", wait_sec=10)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_THE_LOCK, str(cfg.lock_path), "1"],
        stdout=subprocess.PIPE,
        encoding="utf-8",
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "held"
    with activate.locked(cfg):
        assert holder.wait(timeout=10) == 0


def test_locked_releases_on_failure(cfg: config.Config) -> None:
    with contextlib.suppress(RuntimeError), activate.locked(cfg):
        raise RuntimeError("the activation failed")
    with activate.locked(cfg):
        pass


def test_locked_refuses_a_lock_file_it_cannot_open(tmp_path: Path) -> None:
    cfg = _config_with_lock_path(tmp_path / "missing" / "lock")
    with (
        pytest.raises(activate.LockError, match="could not open the lock"),
        activate.locked(cfg),
    ):
        pass


TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-nsrv-aaa-shared-25.11"
#: The `unprivileged_home` of the fixture policy.
HOME = "/var/cache/clan-destiny-deploy"
#: The `unprivileged_user` of the fixture policy.
USER = "clan-destiny-deploy"
#: The activation unit of the machine of the fixture policy.
ACTIVATION_UNIT = "clan-destiny-deploy-nsrv-aaa-shared"


@pytest.mark.parametrize(
    ("action", "switches"),
    [(protocol.Action.SWITCH, True), (protocol.Action.BOOT, False)],
)
def test_the_unit_sets_the_profile_then_boots_then_switches(
    action: protocol.Action, switches: bool, tmp_path: Path
) -> None:
    """The script runs `nix-env`, then `boot`, then `switch` if necessary.

    The test runs the script with stand-in commands that log their
    arguments.
    """
    log = tmp_path / "log"
    toplevel = tmp_path / "toplevel"
    (toplevel / "bin").mkdir(parents=True)
    _recorder(toplevel / "bin" / "switch-to-configuration", log)
    nix_env = tmp_path / "nix-env"
    _recorder(nix_env, log)
    expect(shutil).which.with_args("nix-env").and_return(str(nix_env)).once()

    subprocess.run(activate.activation_argv(str(toplevel), action), check=True)

    expected = [
        f"nix-env -p /nix/var/nix/profiles/system --set {toplevel}",
        "switch-to-configuration boot",
    ]
    if switches:
        expected.append("switch-to-configuration switch")
    assert log.read_text().splitlines() == expected


def test_a_failed_unit_is_an_activation_error(cfg: config.Config) -> None:
    expect(activate).read_generation_label.with_args(TOPLEVEL).and_return(
        "25.11"
    ).once()
    expect(activate).unit_is_running.with_args(ACTIVATION_UNIT).and_return(
        False
    ).once()
    runs_the_activation = fixtures.is_activation_unit(
        unit=ACTIVATION_UNIT, toplevel=TOPLEVEL, action=protocol.Action.SWITCH
    )
    expect(activate).run_unit.with_args_validator(
        runs_the_activation
    ).and_return(4).once()
    expect(activate).current_generation.never()

    with pytest.raises(activate.ActivationError, match="exited 4"):
        activate.activate(cfg, TOPLEVEL, protocol.Action.SWITCH)


class StartCase(NamedTuple):
    #: The error of `subprocess.run`.
    error: OSError
    #: A part of the message of the `ActivationError`.
    message: str


_START_CASES: dict[str, StartCase] = {
    # `subprocess` gives the path of `cwd` for a failed `chdir`.
    "a missing home": StartCase(
        FileNotFoundError(2, "No such file or directory", HOME),
        "could not start nix-store",
    ),
    "an unreadable home": StartCase(
        PermissionError(13, "Permission denied", HOME),
        "could not start nix-store",
    ),
    # A failed change of the user has no path.
    "a refused change of the user": StartCase(
        PermissionError(1, "Operation not permitted"),
        "could not drop to",
    ),
}


@pytest.mark.parametrize(
    ("error", "message"),
    [pytest.param(*case, id=name) for name, case in _START_CASES.items()],
)
def test_a_failed_start_of_the_realise_is_an_activation_error(
    cfg: config.Config, error: OSError, message: str
) -> None:
    assert str(cfg.unprivileged_home) == HOME
    expect(subprocess).run.with_args_validator(_is_realise).and_raise(
        error
    ).once()

    with pytest.raises(activate.ActivationError, match=message):
        activate.realise(cfg, TOPLEVEL)


def _is_realise(argv: list[str], **kwargs: object) -> bool:
    """Accept `nix-store --realise` of `TOPLEVEL`, as `USER` in `HOME`."""
    return (
        argv[:2] == ["nix-store", "--realise"]
        and argv[-1:] == [TOPLEVEL]
        and kwargs.get("user") == USER
        and kwargs.get("cwd") == Path(HOME)
    )


def _recorder(path: Path, log: Path) -> None:
    path.write_text(f'#!/bin/sh\necho "$(basename "$0") $*" >> {log}\n')
    path.chmod(0o755)


#: A child process that takes the lock. The parent test reads the
#: `LockError` traceback on standard error.
_TAKE_THE_LOCK = """
import sys
from pathlib import Path
from clan_destiny.deploy_agent import activate


class Cfg:
    def __init__(self, lock_path: Path, lock_wait_sec: int) -> None:
        self.lock_path = lock_path
        self.lock_wait_sec = lock_wait_sec


with activate.locked(Cfg(Path(sys.argv[1]), int(sys.argv[2]))):
    pass
"""

#: A child process that takes the lock, prints "held", and keeps the lock
#: for the given number of seconds.
_HOLD_THE_LOCK = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(float(sys.argv[2]))
"""


def _config_with_lock_path(lock_path: Path, wait_sec: int = 0) -> config.Config:
    """Return the fixture policy with a temporary lock file.

    Use JSON. In strict mode, pydantic refuses a string for a `Path` in a
    Python dictionary, but accepts it in JSON.
    """
    payload = json.loads((DATA / "config.json").read_text())
    payload["lockPath"] = str(lock_path)
    payload["lockWaitSec"] = wait_sec
    return config.Config.model_validate_json(json.dumps(payload))
