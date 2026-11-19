# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The messages of the evaluator socket.

The request is `evaluate`. The evaluator answers with one record for
each machine or failed attribute, then `evaluate-done` or `failure`.
"""

import enum
from collections.abc import Sequence
from typing import Annotated, Literal, Self

import pydantic

from clan_destiny.buildbot.common import wire


class CacheStatus(enum.StrEnum):
    """The cache status of a job, with the values of nix-eval-jobs."""

    #: All the outputs are valid in the local store.
    LOCAL = "local"
    #: A substituter has all the missing outputs.
    CACHED = "cached"
    #: A derivation must be built.
    NOT_BUILT = "notBuilt"


class Operation(enum.StrEnum):
    EVALUATE = "evaluate"


class EvaluateRequest(wire.Request):
    op: Literal[Operation.EVALUATE]
    ref: wire.RefName
    machines: tuple[wire.MachineName, ...] = pydantic.Field(min_length=1)


Request = Annotated[EvaluateRequest, pydantic.Discriminator("op")]
_REQUEST_ADAPTER: pydantic.TypeAdapter[Request] = pydantic.TypeAdapter(Request)


def decode_request(line: bytes) -> Request:
    return wire.decode(_REQUEST_ADAPTER, line)


#: The largest encoded size of a verdict in a `job` line. The other fields
#: of the record use less than 1024 bytes.
MAX_VARS_BYTES = wire.MAX_LINE_BYTES - 1024

#: The largest encoded size of the machine names in an `evaluate-done`
#: line.
MAX_UNREQUESTED_BYTES = 512

#: The largest encoded size of the shared vars problems in an
#: `evaluate-done` line.
MAX_SHARED_VARS_BYTES = MAX_VARS_BYTES - MAX_UNREQUESTED_BYTES


class VarsVerdict(pydantic.BaseModel):
    """Tell if the vars of one machine are current at the evaluated commit.

    Problems mean that the vars are stale: the pipeline does not deploy,
    but does not fail. An `error` means that the gate did not run: the
    pipeline stops.
    """

    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    problems: tuple[str, ...] = ()
    error: str | None = None

    @classmethod
    def from_problems(cls, problems: Sequence[str]) -> Self:
        return cls(problems=wire.clamp_items(problems, MAX_VARS_BYTES))

    @classmethod
    def from_error(cls, error: str) -> Self:
        return cls(error=wire.clamp_error(error, MAX_VARS_BYTES))

    @property
    def ok(self) -> bool:
        return self.error is None and not self.problems


#: The verdict of a `job` record that has no verdict. It stops the
#: deployment.
VARS_ABSENT = VarsVerdict(
    error="the evaluator sent no vars verdict for this machine"
)


class _Record(wire.Response):
    """The fields of each record.

    Each record has the source path, because the build that a record starts
    reads it before the evaluation ends.
    """

    commit: wire.CommitId
    source_path: wire.StorePath


class JobRecord(_Record):
    """The result of the evaluation of one machine.

    A record does not contain the `neededBuilds` of nix-eval-jobs, which are
    large.
    """

    kind: Literal["job"] = "job"
    machine: wire.MachineName
    drv_path: str
    out_path: str
    #: Only for the log. The build step always runs, because it adds a GC root
    #: for the closure. None when nix-eval-jobs gave no cache status.
    cache_status: CacheStatus | None = None
    #: The default is for an evaluator that is older than the reader.
    vars: VarsVerdict = VARS_ABSENT


class JobError(_Record):
    """An attribute that did not evaluate. The run continues."""

    kind: Literal["job-error"] = "job-error"
    attr: str
    error: str
    #: nix-eval-jobs stopped after this record. A `failure` follows.
    fatal: bool = False
    #: The commit does not have the machine that the caller asked for.
    #: `attr` is the name of the machine.
    absent: bool = False


class EvaluateDone(wire.Response):
    """The last message of a run that sent all its records.

    `shared_vars_problems` lists the shared generators that machines
    define differently. It is a warning and does not stop a machine.

    `unrequested_machines` lists the machines of the commit that the
    caller did not ask for. The names come from the evaluated commit and
    nothing checks their form: use them only in a report.
    """

    kind: Literal["evaluate-done"] = "evaluate-done"
    commit: wire.CommitId
    source_path: wire.StorePath
    jobs: int
    errors: int
    shared_vars_problems: tuple[str, ...] = ()
    unrequested_machines: tuple[str, ...] = ()


class Failure(wire.Response):
    """The last message of a run that failed.

    It can follow records. The failure applies to all of the run, the
    records before it included.
    """

    kind: Literal["failure"] = "failure"
    error: str


Response = Annotated[
    EvaluateDone | Failure | JobError | JobRecord,
    pydantic.Discriminator("kind"),
]
_RESPONSE_ADAPTER: pydantic.TypeAdapter[Response] = pydantic.TypeAdapter(
    Response
)


def decode_response(line: bytes) -> Response:
    return wire.decode(_RESPONSE_ADAPTER, line)
