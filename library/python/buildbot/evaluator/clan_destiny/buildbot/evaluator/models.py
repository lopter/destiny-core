# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Models of the records that nix-eval-jobs writes.

The models keep the fields that they do not declare, because new releases
of nix-eval-jobs add fields. No field reads `isCached`, which is a
deprecated form of `cacheStatus`.
"""

from typing import Self

import pydantic
import pydantic.alias_generators
from clan_destiny.buildbot.common.protocol.evaluator import CacheStatus


class _Record(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="allow",
        frozen=True,
    )

    attr: str
    attr_path: tuple[str, ...] = ()


class JobSuccess(_Record):
    name: str
    system: str
    drv_path: str
    outputs: dict[str, str | None]
    cache_status: CacheStatus | None = None
    needed_builds: tuple[str, ...] = ()
    needed_substitutes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    #: The result of `--apply`. `vars_metadata` and `commit_machines` read
    #: it.
    extra_value: object = None

    @property
    def out_path(self) -> str | None:
        return self.outputs.get("out")

    @property
    def vars_metadata(self) -> object:
        """Return the guarded vars metadata of the machine.

        `vars_gate.gate.read_guarded` reads it.
        """
        return self._extra("vars")

    @property
    def commit_machines(self) -> frozenset[str] | None:
        """Return the names of all the machines of the commit.

        The names come from the evaluated commit, and nothing checks
        their form.

        Returns:
            The names, or None if the record does not have a list of
            names.
        """
        names = self._extra("machines")
        if not isinstance(names, list):
            return None
        if not all(isinstance(name, str) for name in names):
            return None
        return frozenset(names)

    def _extra(self, key: str) -> object:
        if not isinstance(self.extra_value, dict):
            return None
        return self.extra_value.get(key)


class JobError(_Record):
    error: str
    #: True if nix-eval-jobs stopped after this record. The list of
    #: records is then incomplete.
    fatal: bool = False
    #: An aggregate record has this field and an `error`.
    drv_path: str | None = None


def parse_record(payload: dict[str, object]) -> JobSuccess | JobError:
    """Return the model of one record.

    A record with an `error` is a `JobError`, also when it has a `drvPath`.
    """
    if "error" in payload:
        return JobError.model_validate(payload)
    return JobSuccess.model_validate(payload)


class Job(pydantic.BaseModel):
    """A successful record, and the machine and commit that it is for."""

    model_config = pydantic.ConfigDict(frozen=True)

    machine: str
    commit: str
    record: JobSuccess

    @classmethod
    def from_record(cls, commit: str, record: JobSuccess) -> Self:
        # The select expression gives each attribute the name of its machine.
        return cls(machine=record.attr, commit=commit, record=record)

    @property
    def drv_path(self) -> str:
        return self.record.drv_path

    @property
    def out_path(self) -> str | None:
        return self.record.out_path
