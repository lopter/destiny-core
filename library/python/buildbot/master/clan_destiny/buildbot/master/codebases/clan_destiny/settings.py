# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The settings of this codebase.

The master settings give the path of this file. This module reads and
validates it.
"""

import functools
from pathlib import Path
from typing import Self

import pydantic

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny import constants
from clan_destiny.buildbot.master.constants.ssh import (
    CONNECT_TIMEOUT_SEC as SSH_CONNECT_TIMEOUT_SEC,
)
from clan_destiny.buildbot.master.settings import BaseModel, UnixSocketPath


class Error(master_settings.Error):
    """The settings of this codebase are not usable."""


class Tables(BaseModel):
    """The paths of the two tables that Nix writes for this codebase."""

    ownership_path: Path
    signing_policies_path: Path


class Services(BaseModel):
    """The socket of the evaluator on the build host, and its deadlines."""

    evaluator_socket_path: UnixSocketPath
    #: The deadline of `clan-destiny-eval-jobs` for the whole answer.
    evaluator_client_timeout_sec: int = pydantic.Field(ge=1)
    #: The `maxTime` of the evaluation step. It must be longer than the
    #: deadline of the client.
    evaluator_step_max_time_sec: int = pydantic.Field(ge=1)

    @pydantic.model_validator(mode="after")
    def _the_step_outlasts_the_client(self) -> Self:
        """Make sure that the step deadline is longer than the client one.

        If buildbot stops the step first, the log does not show the error
        of the client.
        """
        step = self.evaluator_step_max_time_sec
        if step <= self.evaluator_client_timeout_sec:
            raise ValueError(
                f"the evaluation step's maxTime "
                f"({self.evaluator_step_max_time_sec}s) must be longer than "
                f"the client's deadline ({self.evaluator_client_timeout_sec}s)"
            )
        return self


class SshIdentity(BaseModel):
    """An ssh key, and the `known_hosts` file for the remote hosts.

    The deploy targets use a strict host key check, thus ssh must use
    this `known_hosts` file.
    """

    identity_path: Path
    known_hosts_path: Path


class Signer(SshIdentity):
    """The address of the signer, and the key of the build host for it.

    The sign step runs on the build host. On the signer host, the key
    has a forced command that runs the signer only.
    """

    #: The host name for ssh. The `known_hosts` file must contain it.
    host: str = pydantic.Field(min_length=1)
    #: The user of the signer on that host. Its `authorized_keys` line
    #: has the forced command.
    user: str = pydantic.Field(min_length=1)


class Deploy(BaseModel):
    """The two ssh keys of a deployment, and the deadlines of its steps.

    Only the key of the master can activate a system, and it is not on
    the build host. The key of the worker can only add a garbage
    collector root. Do not use one key for the two: a compromised
    master can run commands as the worker user.

    The Nix module sets a deadline only if the deployment sets one.
    Thus the defaults are here.
    """

    master: SshIdentity
    worker: SshIdentity
    #: The deadline of the copy to a zone cache. The copy has no silence
    #: timeout, because the receiver prints nothing while it substitutes.
    #: A first copy to cdg takes hours.
    copy_max_time_sec: int = pydantic.Field(default=8 * 3600, gt=0)
    #: The deadline of the activation on a target. The step also has a
    #: silence timeout.
    activate_max_time_sec: int = pydantic.Field(default=2 * 3600, gt=0)
    #: The deadline of the request that adds a root on a zone receiver.
    #: The agent checks the signatures of the closure, and waits for
    #: another request for the same machine. It must be longer than the
    #: ssh connect timeout.
    register_root_max_time_sec: int = pydantic.Field(
        default=300, gt=SSH_CONNECT_TIMEOUT_SEC
    )
    #: The deadline of the step that adds the signatures of the build host
    #: to the copies of a zone receiver. It covers the two path info reads
    #: and the ssh request. It must be longer than the ssh connect
    #: timeout.
    add_signatures_max_time_sec: int = pydantic.Field(
        default=300, gt=SSH_CONNECT_TIMEOUT_SEC
    )
    #: The deadline of the probe of a target. The agent answers a ping
    #: at once. It must be longer than the ssh connect timeout, so that an
    #: offline target gives the connect error of ssh.
    probe_max_time_sec: int = pydantic.Field(
        default=120, gt=SSH_CONNECT_TIMEOUT_SEC
    )


class CodebaseSettings(BaseModel):
    """The settings of this codebase for this deployment."""

    #: The URL of the repository. The master finds the codebase of a
    #: change from it, and the force schedulers use it. The master does
    #: not clone it.
    repository: str = pydantic.Field(min_length=1)
    tables: Tables
    services: Services
    signer: Signer
    deploy: Deploy

    @classmethod
    def from_path(cls, path: Path) -> Self:
        try:
            return cls.model_validate_json(path.read_text())
        except (OSError, ValueError) as ex:
            raise Error(
                f"{path} is not a usable settings file for the "
                f"{constants.NAME} codebase: {ex}"
            ) from ex


def current() -> CodebaseSettings:
    """Return the settings of this codebase for this deployment.

    Raises:
        Error: The settings file is missing or not valid.
    """
    return _read(master_settings.current().codebase_path(constants.NAME))


@functools.cache
def _read(path: Path) -> CodebaseSettings:
    """Read the settings once for each path.

    The file is in the nix store, thus its content cannot change while
    its path stays the same.
    """
    return CodebaseSettings.from_path(path)


def forget() -> None:
    """Forget the settings that were read, for the tests."""
    _read.cache_clear()
