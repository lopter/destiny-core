# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The configuration of the evaluator service.

Nix writes the file with camel case names, and `validate-config` checks it
at build time.
"""

import re
from pathlib import Path
from typing import Self

import pydantic
import pydantic.alias_generators
from clan_destiny.buildbot.common import records


class BaseModel(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class Config(BaseModel):
    #: The repository of each reference. A request cannot change it.
    repository: str
    flake_attr: str
    #: A regular expression for the names of `flake_attr` that are not
    #: machines, for example installer images. The evaluator does not
    #: report a name that fully matches as a machine of the commit. None
    #: keeps each name.
    non_machines_pattern: str | None = None
    workers: int = pydantic.Field(ge=1)
    max_memory_size_mib: int = pydantic.Field(ge=256)
    gc_roots_dir: Path
    #: The directory of the evaluation logs. Each run keeps standard error
    #: in a log, because NixOS warnings would mix with the JSON records.
    state_dir: Path
    #: The shared record store. This service owns it. The CI group, which
    #: contains the account of the signer, can read it.
    records_dir: Path
    #: The number of records for each reference. See `records.Store`.
    records_kept: int = pydantic.Field(
        default=records.DEFAULT_RECORDS_KEPT, ge=1
    )
    #: The number of records in the store, for all references.
    records_max: int = pydantic.Field(default=records.DEFAULT_RECORDS_MAX, ge=1)
    #: The accounts that can connect. The list names accounts and not a
    #: group, thus a new member of the socket group cannot connect.
    peer_users: frozenset[str]
    # The timeouts have no defaults. Nix writes them and the orchestrator
    # reads the same values, thus a default here can only disagree.

    #: The timeout of `git ls-remote`, for an unreachable git server.
    ls_remote_timeout_sec: int = pydantic.Field(ge=1)
    #: The timeout of `nix flake metadata`. It fetches the tree into the
    #: store, thus it needs more time than `git ls-remote`.
    source_timeout_sec: int = pydantic.Field(ge=1)
    #: The timeout of nix-eval-jobs. It includes the vars gate metadata.
    evaluate_timeout_sec: int = pydantic.Field(ge=60)
    #: The time that a peer has to send its request. `_evaluate` increases
    #: the socket timeout after it reads the request.
    request_timeout_sec: int = pydantic.Field(ge=1)
    #: The time that a process has to stop after each signal. It limits
    #: each wait on the subprocess.
    grace_sec: int = pydantic.Field(ge=1)
    #: The maximum time from the read of a request to the response. The
    #: deadlines of the client and the orchestrator step are longer, thus
    #: the response arrives before they expire.
    deadline_sec: int = pydantic.Field(ge=1)
    #: If True, the host cannot suspend while the evaluation subprocess
    #: runs.
    inhibit_sleep: bool = True

    @pydantic.model_validator(mode="after")
    def _deadline_covers_the_work(self) -> Self:
        """Make sure that the deadline covers the worst case.

        The worst case is the three timeouts, then a SIGTERM and a SIGKILL
        with the grace time each.
        """
        worst = (
            self.ls_remote_timeout_sec
            + self.source_timeout_sec
            + self.evaluate_timeout_sec
            + 2 * self.grace_sec
        )
        if self.deadline_sec < worst:
            raise ValueError(
                f"deadlineSec is {self.deadline_sec} and the work it bounds "
                f"can take {worst} seconds"
            )
        return self

    @pydantic.model_validator(mode="after")
    def _cap_holds_one_reference(self) -> Self:
        if self.records_max < self.records_kept:
            raise ValueError(
                f"recordsMax is {self.records_max}, fewer than the "
                f"{self.records_kept} records one reference keeps"
            )
        return self

    @pydantic.field_validator("peer_users")
    @classmethod
    def _not_empty(cls, value: frozenset[str]) -> frozenset[str]:
        if not value:
            raise ValueError(
                "peerUsers must not be empty: an evaluator no account may "
                "connect to can only ever refuse"
            )
        return value

    @pydantic.field_validator("non_machines_pattern")
    @classmethod
    def _is_a_regular_expression(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            re.compile(value)
        except re.error as ex:
            raise ValueError(
                f"nonMachinesPattern is not a regular expression: {ex}"
            ) from ex
        return value

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())

    def is_machine(self, name: str) -> bool:
        """Return False for a name of `flake_attr` that is not a machine."""
        if self.non_machines_pattern is None:
            return True
        return re.fullmatch(self.non_machines_pattern, name) is None
