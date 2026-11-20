# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests of the evaluator socket handler.

The tests call the real handler with a socket pair and a byte buffer, and
replace nix-eval-jobs, the reference resolution and the vars rules.
"""

import io
import json
import os
import socket
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from clan_destiny.buildbot.common import records, refs
from clan_destiny.buildbot.common.protocol import evaluator as protocol
from clan_destiny.buildbot.vars_gate import gate
from clan_destiny.common import netstrings
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.evaluator import config, evaluate, models, server

#: The data directory of this package.
DATA = Path(__file__).parent / "data"

REF = "refs/heads/wip"
COMMIT = "a" * 40
SOURCE = f"/nix/store/{'1' * 32}-source"
SHARED = "nsrv-aaa-shared"
OWNED = "wks-aaa-owned"
MACHINES = (SHARED, OWNED)
ADDED = "nsrv-ccc-added"
INSTALLER = "nixos-installer-x86_64-linux"


def _metadata(**generators: object) -> dict[str, object]:
    """Return a successful result of `gate.guarded_metadata`."""
    return {
        "ok": True,
        "value": {"defaultGroups": [], "generators": generators},
    }


def _shared(validation_hash: str | None) -> dict[str, object]:
    return {
        "share": True,
        "validationHash": validation_hash,
        "dependencies": [],
        "prompts": {},
        "files": {},
    }


def _success(
    machine: str,
    vars: dict[str, object] | None = None,
    commit_machines: Sequence[str] = (SHARED, OWNED),
    **fields: object,
) -> models.JobSuccess:
    """Return a successful record.

    Args:
        vars: The guarded vars metadata. The default is metadata with no
            generator.
        commit_machines: The machines of the evaluated commit.
    """
    payload: dict[str, object] = {
        "attr": machine,
        "attrPath": [machine],
        "name": f"nixos-system-{machine}-25.11",
        "system": "x86_64-linux",
        "drvPath": _drv(machine),
        "outputs": {"out": _top(machine)},
        "cacheStatus": "notBuilt",
        "extraValue": {
            "vars": _metadata() if vars is None else vars,
            "machines": list(commit_machines),
        },
    }
    payload.update(fields)
    return models.JobSuccess.model_validate(payload)


def _drv(machine: str) -> str:
    return f"/nix/store/{'2' * 32}-nixos-system-{machine}-25.11.drv"


def _top(machine: str) -> str:
    return f"/nix/store/{'0' * 32}-nixos-system-{machine}-25.11"


@pytest.fixture
def records_dir(tmp_path: Path) -> Path:
    return tmp_path / "evaluations"


@pytest.fixture
def cfg(tmp_path: Path, records_dir: Path) -> config.Config:
    """Return the fixture configuration, with temporary directories.

    The fixture goes through JSON, because the strict mode of pydantic
    refuses a path as a `str` in a Python dictionary.
    """
    payload = json.loads((DATA / "evaluator-config.json").read_text())
    payload["gcRootsDir"] = str(tmp_path / "gcroots")
    payload["stateDir"] = str(tmp_path / "state")
    payload["recordsDir"] = str(records_dir)
    return config.Config.model_validate_json(json.dumps(payload))


def test_a_record_is_written_before_it_is_announced(
    cfg: config.Config, records_dir: Path
) -> None:
    """Check that the store has each record before the handler sends it.

    The test looks during each write, because after the run the two orders
    give the same result.
    """
    announced: list[str] = []
    wfile = io.BytesIO()
    store = records.Store(records_dir)
    original = store.add

    def add(**kwargs: str) -> None:
        assert kwargs["ref"] == REF
        announced.append(_announced_machines(wfile.getvalue()))
        original(**kwargs)

    store.add = add  # type: ignore[method-assign]
    buffers = _run(
        cfg,
        [_success(SHARED), _success(OWNED)],
        store=store,
        wfile=wfile,
        checks=2,
    )

    # At each write, the handler did not send that machine yet.
    assert announced == ["", SHARED]
    assert _announced_machines(buffers.raw()) == f"{SHARED} {OWNED}"
    for machine in (SHARED, OWNED):
        evaluation = records.Store(records_dir).get(COMMIT)
        assert evaluation is not None
        assert evaluation.toplevel_for(machine) == _top(machine)


def test_a_successful_run_reports_what_the_pipeline_needs(
    cfg: config.Config,
) -> None:
    buffers = _run(cfg, [_success(SHARED, cacheStatus="local")])
    messages = buffers.messages()

    record = messages[0]
    assert isinstance(record, protocol.JobRecord)
    assert record.machine == SHARED
    assert record.drv_path == _drv(SHARED)
    assert record.out_path == _top(SHARED)
    assert record.cache_status is protocol.CacheStatus.LOCAL
    done = messages[-1]
    assert isinstance(done, protocol.EvaluateDone)
    assert (done.jobs, done.errors) == (1, 0)


@pytest.mark.parametrize(
    "record",
    [
        models.JobError.model_validate(
            {"attr": "broken", "error": "error: nope"}
        ),
        models.JobError.model_validate(
            {
                "attr": "aggregate",
                "error": "error: one of the dependencies failed",
                "drvPath": _drv("aggregate"),
            }
        ),
    ],
    ids=["error", "aggregate-with-a-drv-path"],
)
def test_a_failed_attribute_is_announced_and_not_recorded(
    cfg: config.Config, records_dir: Path, record: models.JobError
) -> None:
    """Check that a failed attribute is sent, not stored, and counted."""
    buffers = _run(cfg, [record, _success(SHARED)])
    messages = buffers.messages()

    assert isinstance(messages[0], protocol.JobError)
    assert (messages[0].fatal, messages[0].absent) == (False, False)
    assert isinstance(messages[-1], protocol.EvaluateDone)
    assert messages[-1].errors == 1
    evaluation = records.Store(records_dir).get(COMMIT)
    assert evaluation is not None
    assert set(evaluation.toplevels) == {SHARED}


def test_an_absent_machine_is_announced_and_not_recorded(
    cfg: config.Config, records_dir: Path
) -> None:
    """Check that an absent machine is an error with the `absent` mark."""
    buffers = _run(cfg, [evaluate.Absent(machine=OWNED), _success(SHARED)])
    messages = buffers.messages()

    assert isinstance(messages[0], protocol.JobError)
    assert (messages[0].attr, messages[0].absent) == (OWNED, True)
    assert isinstance(messages[-1], protocol.EvaluateDone)
    assert messages[-1].errors == 1
    evaluation = records.Store(records_dir).get(COMMIT)
    assert evaluation is not None
    assert set(evaluation.toplevels) == {SHARED}


def test_a_fatal_record_ends_the_run(cfg: config.Config) -> None:
    """Check that a fatal record gives a `failure` and no `evaluate-done`."""
    fatal = models.JobError.model_validate(
        {"attr": "", "error": "error: out of memory", "fatal": True}
    )
    buffers = _run(cfg, [_success(SHARED), fatal])
    messages = buffers.messages()

    assert isinstance(messages[0], protocol.JobRecord)
    assert isinstance(messages[1], protocol.JobError)
    assert messages[1].fatal is True
    assert isinstance(messages[-1], protocol.Failure)
    assert "aborted" in messages[-1].error
    assert not any(
        isinstance(message, protocol.EvaluateDone) for message in messages
    )


def test_a_success_with_no_output_is_an_error_and_not_a_job(
    cfg: config.Config,
) -> None:
    buffers = _run(cfg, [_success(SHARED, outputs={})], checks=0)
    messages = buffers.messages()

    assert isinstance(messages[0], protocol.JobError)
    assert "no `out` output" in messages[0].error


def test_dependent_jobs_fail_the_run_and_stop_the_announcements(
    cfg: config.Config,
) -> None:
    buffers = _run(
        cfg,
        [
            _success(SHARED),
            _success(OWNED, neededBuilds=[_drv(SHARED)]),
        ],
    )
    messages = buffers.messages()

    assert _announced_machines(buffers.raw()) == SHARED
    assert isinstance(messages[-1], protocol.Failure)
    assert "not independent" in messages[-1].error


def _announced_machines(raw: bytes) -> str:
    """Return the machines of the job records that the handler sent."""
    machines = []
    for frame in _frames(raw):
        message = protocol.decode_response(frame)
        if isinstance(message, protocol.JobRecord):
            machines.append(message.machine)
    return " ".join(machines)


def test_each_record_carries_its_machines_vars_verdict(
    cfg: config.Config,
) -> None:
    buffers = _run(
        cfg,
        [_success(SHARED), _success(OWNED)],
        problems={SHARED: ["x/y: is missing"]},
        checks=2,
    )
    jobs = {
        message.machine: message
        for message in buffers.messages()
        if isinstance(message, protocol.JobRecord)
    }
    assert jobs[SHARED].vars.problems == ("x/y: is missing",)
    assert not jobs[SHARED].vars.ok
    assert jobs[OWNED].vars.ok


def test_metadata_that_did_not_evaluate_is_no_verdict(
    cfg: config.Config,
) -> None:
    """Check that metadata with `ok` False gives a verdict with an error.

    The handler still sends the record, and the other machine has a
    normal verdict.
    """
    buffers = _run(
        cfg,
        [_success(SHARED, vars={"ok": False}), _success(OWNED)],
    )
    messages = buffers.messages()
    jobs = {m.machine: m for m in messages if isinstance(m, protocol.JobRecord)}
    error = jobs[SHARED].vars.error
    assert error is not None
    assert "did not evaluate" in error
    assert jobs[OWNED].vars.ok
    assert isinstance(messages[-1], protocol.EvaluateDone)


def test_shared_generator_conflicts_arrive_on_evaluate_done(
    cfg: config.Config,
) -> None:
    """Check that a conflict does not change the verdicts of the records."""
    buffers = _run(
        cfg,
        [
            _success(SHARED, vars=_metadata(common=_shared(None))),
            _success(OWNED, vars=_metadata(common=_shared("sha256-x"))),
        ],
        checks=2,
    )
    messages = buffers.messages()
    jobs = [m for m in messages if isinstance(m, protocol.JobRecord)]
    assert all(job.vars.ok for job in jobs)
    done = messages[-1]
    assert isinstance(done, protocol.EvaluateDone)
    assert len(done.shared_vars_problems) == 1
    assert "common" in done.shared_vars_problems[0]


def test_machines_that_the_caller_did_not_ask_for_arrive_on_evaluate_done(
    cfg: config.Config,
) -> None:
    """A name that the configuration excludes is not one of them."""
    in_commit = (ADDED, INSTALLER, SHARED, OWNED)
    buffers = _run(
        cfg,
        [
            _success(SHARED, commit_machines=in_commit),
            _success(OWNED, commit_machines=in_commit),
        ],
        checks=2,
    )
    done = buffers.messages()[-1]

    assert isinstance(done, protocol.EvaluateDone)
    assert done.unrequested_machines == (ADDED,)


def test_a_run_with_no_job_reports_no_unrequested_machine(
    cfg: config.Config,
) -> None:
    """Only a job carries the machines of the commit."""
    error = models.JobError.model_validate(
        {"attr": SHARED, "error": "error: nope"}
    )
    buffers = _run(cfg, [error, evaluate.Absent(machine=OWNED)], checks=0)
    done = buffers.messages()[-1]

    assert isinstance(done, protocol.EvaluateDone)
    assert done.unrequested_machines == ()


def test_a_record_the_protocol_refuses_is_never_written(
    cfg: config.Config, records_dir: Path
) -> None:
    """Check that the store does not keep a record that the protocol refuses."""
    nested = _success(SHARED, attr=f"{SHARED}.nested")
    buffers = _run(cfg, [nested])
    messages = buffers.messages()

    assert isinstance(messages[-1], protocol.Failure)
    assert records.Store(records_dir).get(COMMIT) is None


def test_each_run_appends_its_section_to_the_commits_log(
    cfg: config.Config,
) -> None:
    _run(cfg, [_success(SHARED)])
    _run(cfg, [_success(SHARED)])

    log = (cfg.state_dir / "logs" / f"{COMMIT}.log").read_text()
    assert log.count(evaluate.RUN_HEADER) == 2
    assert REF in log


def test_logs_are_pruned_beside_the_records(
    cfg: config.Config, records_dir: Path
) -> None:
    """Check that the logs of stored commits and the newest others stay."""
    logs = cfg.state_dir / "logs"
    logs.mkdir(parents=True)
    unrecorded = [f"{index:040x}" for index in range(cfg.records_kept + 2)]
    for age, commit in enumerate(unrecorded):
        path = logs / f"{commit}.log"
        path.write_text("old\n")
        os.utime(path, (1_700_000_000 + age, 1_700_000_000 + age))

    _run(cfg, [_success(SHARED)])

    remaining = {path.stem for path in logs.glob("*.log")}
    assert COMMIT in remaining
    assert unrecorded[0] not in remaining
    assert unrecorded[-1] in remaining
    assert len(remaining - {COMMIT}) == cfg.records_kept


def test_a_run_keeps_the_roots_of_what_it_recorded(
    cfg: config.Config,
) -> None:
    """Check that only the roots of stored commits stay after a run."""
    stale = "f" * 40
    # The stand-in of nix-eval-jobs does not make roots, thus make them.
    for commit in (stale, COMMIT):
        (cfg.gc_roots_dir / commit).mkdir(parents=True)

    _run(cfg, [_success(SHARED)])

    assert (cfg.gc_roots_dir / COMMIT).is_dir()
    assert not (cfg.gc_roots_dir / stale).exists()


def test_a_failed_root_pruning_still_prunes_the_logs(
    cfg: config.Config,
) -> None:
    """The error of `prune_gc_roots` is a warning, after the response."""
    logs = cfg.state_dir / "logs"
    logs.mkdir(parents=True)
    unrecorded = [f"{index:040x}" for index in range(cfg.records_kept + 1)]
    for commit in unrecorded:
        (logs / f"{commit}.log").write_text("old\n")
    denied = PermissionError(13, "Permission denied", str(cfg.gc_roots_dir))
    expect(evaluate).prune_gc_roots.with_args(cfg, {COMMIT}).and_raise(
        denied
    ).once()

    _run(cfg, [_success(SHARED)])

    assert len(list(logs.glob("*.log"))) == cfg.records_kept + 1


def test_a_deleted_branch_keeps_no_record(
    cfg: config.Config, records_dir: Path
) -> None:
    """Check that a run forgets a reference that the remote does not list."""
    (cfg.gc_roots_dir / COMMIT).mkdir(parents=True)
    _run(cfg, [_success(SHARED)], heads={"refs/heads/other"})

    assert records.Store(records_dir).get(COMMIT) is None
    assert not (cfg.gc_roots_dir / COMMIT).exists()


def test_a_peer_outside_the_accepted_accounts_is_refused(
    cfg: config.Config,
) -> None:
    buffers = _run(
        cfg,
        [],
        accepted_uids=frozenset({os.getuid() + 1}),
        checks=0,
        refused=True,
    )
    messages = buffers.messages()

    assert isinstance(messages[0], protocol.Failure)
    assert "is not an account this service accepts" in messages[0].error


class _Buffers:
    """The bytes that the handler wrote."""

    def __init__(self, wfile: io.BytesIO) -> None:
        self._wfile = wfile

    def raw(self) -> bytes:
        return self._wfile.getvalue()

    def messages(self) -> list[protocol.Response]:
        return [
            protocol.decode_response(frame) for frame in _frames(self.raw())
        ]


def _frames(raw: bytes) -> list[bytes]:
    """Return each netstring that the handler wrote, in order.

    A malformed frame raises an error here.
    """
    session = netstrings.decode.Session()
    session.recv(raw)
    session.close()
    return list(session.decode_all())


def _run(
    cfg: config.Config,
    stream: Sequence[models.JobSuccess | models.JobError | evaluate.Absent],
    store: records.Store | None = None,
    accepted_uids: frozenset[int] | None = None,
    wfile: io.BytesIO | None = None,
    problems: dict[str, list[str]] | None = None,
    heads: set[str] | None = None,
    checks: int = 1,
    refused: bool = False,
) -> _Buffers:
    """Send one evaluate request to the real handler.

    Args:
        problems: The vars problems of each machine. The default is no
            problem.
        heads: The references on the remote. The default is `REF`.
        checks: The number of `gate.check_machine` calls.
        refused: The handler refuses the peer, thus it does not resolve,
            evaluate or prune.
    """

    def check_machine(
        source: Path, machine: str, metadata: gate.Metadata
    ) -> Iterator[str]:
        return iter((problems or {}).get(machine, []))

    expect(gate).check_machine.and_return_result_of(check_machine).exactly(
        checks
    )

    def is_this_request(
        given: config.Config,
        ref: str,
        commit: str,
        machines: Sequence[str],
        log_path: Path,
    ) -> bool:
        return (given, ref, commit) == (cfg, REF, COMMIT) and tuple(
            machines
        ) == MACHINES

    def run(
        *args: object, **kwargs: object
    ) -> Iterator[models.JobSuccess | models.JobError | evaluate.Absent]:
        return iter(stream)

    resolve = expect(refs).resolve.with_args(
        repository=cfg.repository,
        ref=REF,
        timeout_sec=cfg.ls_remote_timeout_sec,
    )
    list_heads = expect(refs).list_heads.with_args(
        repository=cfg.repository, timeout_sec=cfg.ls_remote_timeout_sec
    )
    source_path = expect(evaluate).source_path.with_args(cfg, REF, COMMIT)
    evaluation = expect(evaluate).run.with_args_validator(is_this_request)
    calls = 0 if refused else 1
    resolve.and_return(COMMIT).exactly(calls)
    list_heads.and_return(heads or {REF}).exactly(calls)
    source_path.and_return(SOURCE).exactly(calls)
    evaluation.and_return_result_of(run).exactly(calls)

    handler = server.Handler.__new__(server.Handler)
    handler.config = cfg
    handler.records = store or records.Store(cfg.records_dir)
    handler.accepted_uids = (
        frozenset({os.getuid()}) if accepted_uids is None else accepted_uids
    )
    handler.eval_log_dir = cfg.state_dir / "logs"
    request = protocol.EvaluateRequest(
        op=protocol.Operation.EVALUATE, ref=REF, machines=MACHINES
    )
    written = io.BytesIO() if wfile is None else wfile
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with ours, theirs:
        handler.connection = ours
        handler.wfile = written
        # The handler reads the request from the connection, not from
        # `rfile`.
        theirs.sendall(request.to_frame())
        theirs.shutdown(socket.SHUT_WR)
        handler.handle()
    return _Buffers(written)
