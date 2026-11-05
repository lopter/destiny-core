# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Helpers shared by the step modules."""

from collections.abc import Callable, Iterable, Sequence
from typing import Any, ClassVar, TypeVar, cast

from buildbot import interfaces
from buildbot.process import buildstep, remotecommand
from twisted.internet import defer

from clan_destiny.buildbot.master.constants.ssh import (
    CONNECT_TIMEOUT_SEC as SSH_CONNECT_TIMEOUT_SEC,
)

_T = TypeVar("_T")


def rendered(value: interfaces.IMaybeRenderableType[_T]) -> _T:
    """Give the type that a renderable step argument has in `run`.

    Before `run`, `BuildStep._render_renderables` replaces each attribute
    in `renderables` with its rendered value. A type checker cannot follow
    this `setattr`. This function does not change the value.
    """
    return cast(_T, value)


def inhibited(
    command: Sequence[str], who: str, why: str | None = None
) -> list[str]:
    """Wrap `command` so that it holds a sleep lock while it runs.

    The build host suspends when it looks idle. `systemd-inhibit` holds
    the lock until `command` exits, and exits with the status of `command`.

    An unprivileged service needs a polkit grant on the inhibit action.
    Without the grant, the command fails with an authentication error.

    Args:
        command: The command to wrap.
        who: The `--who=` of the lock.
        why: The `--why=` of the lock. The default is `who`.

    Returns:
        The `systemd-inhibit` command line.
    """
    return [
        "systemd-inhibit",
        "--what=sleep",
        f"--who={who}",
        f"--why={why or who}",
        *command,
    ]


class SleepLockedShellMixin(buildstep.ShellMixin):
    """Make a shell step whose commands keep the build host awake.

    `makeRemoteShellCommand` wraps each command with `inhibited`. A step
    that runs on the master-local worker sets `sleep_lock` to false. The
    buildbot account of the master has no grant on the inhibit action,
    thus the lock would make the command fail.

    Raises:
        TypeError: The command is a shell string and not an argument list.
    """

    #: Whether commands of this step take the lock.
    sleep_lock: ClassVar[bool] = True

    def makeRemoteShellCommand(
        self,
        collectStdout: bool = False,
        collectStderr: bool = False,
        stdioLogName: str = "stdio",
        **overrides: Any,
    ) -> defer.Deferred[remotecommand.RemoteShellCommand]:
        if self.sleep_lock:
            # The assertion lets the type checker see the step attributes.
            assert isinstance(self, buildstep.BuildStep)
            command = overrides.get("command", self.command)
            if command is None or isinstance(command, str):
                # With a shell string, `systemd-inhibit` would run a
                # program that has the full command line as its name.
                raise TypeError(
                    f"{self.name}: a sleep-locked command must be an "
                    "argument list"
                )
            builder = str(self.getProperty("buildername", "") or "")
            overrides["command"] = inhibited(
                [str(word) for word in command],
                who=self.name,
                why=f"{builder}: {self.name}" if builder else None,
            )
        deferred: defer.Deferred[remotecommand.RemoteShellCommand] = (
            super().makeRemoteShellCommand(
                collectStdout=collectStdout,
                collectStderr=collectStderr,
                stdioLogName=stdioLogName,
                **overrides,
            )
        )
        return deferred


def ssh_command(
    target: str,
    *,
    identity: str,
    known_hosts: str,
    user: str = "root",
    connect_timeout: int = SSH_CONNECT_TIMEOUT_SEC,
) -> list[str]:
    """Make an ssh command line that does not use the ambient configuration.

    `-F none` makes ssh read no configuration file, where a `Host` block
    can change the host name, the port or the proxy, and no option below
    overrides that. `IdentitiesOnly` makes ssh try only `identity`, and
    not the keys of the agent or of `~/.ssh`. `StrictHostKeyChecking` refuses a host key
    that is not in `known_hosts`, and `GlobalKnownHostsFile=/dev/null`
    makes `known_hosts` the only file that ssh reads host keys from.
    `BatchMode` makes a refused key fail the command, and not wait at a
    prompt.

    Returns:
        The command line, without the remote command.
    """
    return [
        "ssh",
        "-F",
        "none",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        f"ConnectTimeout={connect_timeout}",
        "-i",
        identity,
        f"{user}@{target}",
    ]


def chain_do_step_if(
    *predicates: Callable[[buildstep.BuildStep], bool],
) -> Callable[[buildstep.BuildStep], bool]:
    """Combine `doStepIf` predicates.

    Returns:
        A predicate that is true when all of `predicates` are true.
    """

    def predicate(step: buildstep.BuildStep) -> bool:
        return all(p(step) for p in predicates)

    return predicate


def one_line_summary(counts: Iterable[tuple[str, int]]) -> str:
    """Format `key=count` pairs for the result summary of a step."""
    return " ".join(f"{key}={value}" for key, value in counts)
