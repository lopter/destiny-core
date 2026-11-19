# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests of the nix-eval-jobs subprocess and of its garbage collection roots."""

import json
import secrets
import signal
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import NamedTuple, Self

import pydantic
import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.evaluator import config, evaluate, models

#: The data directory of this package.
DATA = Path(__file__).parent / "data"

COMMIT = "a" * 40
REF = "refs/heads/wip"
MACHINES = ("nsrv-aaa-shared", "wks-aaa-owned")
ABSENT_TOKEN = "0123456789abcdef"

_RECORD = {
    "attr": "nsrv-aaa-shared",
    "drvPath": f"/nix/store/{'b' * 32}-nixos-system-nsrv-aaa-shared.drv",
    "outputs": {"out": f"/nix/store/{'c' * 32}-nixos-system-nsrv-aaa-shared"},
    "name": "nixos-system-nsrv-aaa-shared-25.11",
    "system": "x86_64-linux",
    "cacheStatus": "notBuilt",
}
_AGGREGATE = {
    "attr": "aggregate",
    "error": "error: one of the dependencies failed",
    "drvPath": f"/nix/store/{'d' * 32}-aggregate.drv",
}


class _FakeProcess:
    """A stand-in for `subprocess.Popen`, used as a context manager.

    Stub `kill_group` in each test that uses it. If not, `os.killpg`
    sends a signal to the real process group of the fake `pid`.
    """

    PID = 424242

    def __init__(self, lines: Sequence[bytes], returncode: int) -> None:
        self.stdout: Iterator[bytes] = iter(lines)
        self._returncode = returncode
        self.pid = self.PID
        self._exited = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def poll(self) -> int | None:
        """Return None until `wait` is called."""
        return self._returncode if self._exited else None

    def wait(self, timeout: float | None = None) -> int:
        """Mark the process as stopped and return its exit code."""
        self._exited = True
        return self._returncode


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    """Return the fixture configuration, with temporary directories.

    The fixture goes through JSON, because the strict mode of pydantic
    refuses a path as a `str` in a Python dictionary.
    """
    payload = json.loads((DATA / "evaluator-config.json").read_text())
    payload["gcRootsDir"] = str(tmp_path / "gcroots")
    payload["stateDir"] = str(tmp_path / "state")
    payload["recordsDir"] = str(tmp_path / "records")
    return config.Config.model_validate_json(json.dumps(payload))


class NonMachinesCase(NamedTuple):
    pattern: str | None
    name: str
    is_machine: bool


_NON_MACHINES_CASES: dict[str, NonMachinesCase] = {
    "no-pattern": NonMachinesCase(
        pattern=None, name="nixos-installer-x86_64-linux", is_machine=True
    ),
    "full-match": NonMachinesCase(
        pattern="nixos-installer-.*",
        name="nixos-installer-x86_64-linux",
        is_machine=False,
    ),
    "match-of-a-part-only": NonMachinesCase(
        pattern="nixos-installer", name="nixos-installer-2", is_machine=True
    ),
    "no-match": NonMachinesCase(
        pattern="nixos-installer-.*", name=MACHINES[0], is_machine=True
    ),
}


@pytest.mark.parametrize(
    "pattern, name, is_machine",
    tuple(_NON_MACHINES_CASES.values()),
    ids=tuple(_NON_MACHINES_CASES),
)
def test_only_a_full_match_of_the_pattern_is_not_a_machine(
    cfg: config.Config, pattern: str | None, name: str, is_machine: bool
) -> None:
    patterned = cfg.model_copy(update={"non_machines_pattern": pattern})

    assert patterned.is_machine(name) is is_machine


def test_a_pattern_that_is_not_a_regular_expression_is_refused() -> None:
    payload = json.loads((DATA / "evaluator-config.json").read_text())
    payload["nonMachinesPattern"] = "nixos-installer-("

    with pytest.raises(pydantic.ValidationError, match="nonMachinesPattern"):
        config.Config.model_validate_json(json.dumps(payload))


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "eval.log"


def _popen(lines: Sequence[bytes], returncode: int) -> list[list[str]]:
    """Replace `Popen`, and return the list of the argv that it gets."""
    recorded: list[list[str]] = []

    def run(argv: Sequence[str], **kwargs: object) -> _FakeProcess:
        recorded.append(list(argv))
        return _FakeProcess(lines, returncode)

    expect(subprocess).Popen.and_return_result_of(run).once()
    return recorded


def _signals(times: int) -> list[tuple[int, int]]:
    """Replace `kill_group`, and return the list of the signals.

    Args:
        times: The number of signals that the test expects.
    """
    sent: list[tuple[int, int]] = []

    def kill_group(pid: int, number: int) -> None:
        sent.append((pid, number))

    expect(evaluate).kill_group.and_return_result_of(kill_group).exactly(times)
    return sent


def test_a_group_that_will_not_die_is_escalated(
    cfg: config.Config, log_path: Path
) -> None:
    """Check that `_terminate` sends SIGTERM, then SIGKILL, to the group."""
    sent = _signals(times=2)

    class _Stubborn(_FakeProcess):
        def wait(self, timeout: float | None = None) -> int:
            if timeout is not None and not self._exited:
                raise subprocess.TimeoutExpired(cmd="nix-eval-jobs", timeout=1)
            self._exited = True
            return 0

    evaluate._terminate(_Stubborn([], 0), grace_sec=1)

    assert [number for _, number in sent] == [
        signal.SIGTERM,
        signal.SIGKILL,
    ]
    assert {pid for pid, _ in sent} == {_FakeProcess.PID}


def test_a_group_that_is_already_gone_is_not_signalled(
    cfg: config.Config,
) -> None:
    sent = _signals(times=0)
    finished = _FakeProcess([], 0)
    finished.wait()

    evaluate._terminate(finished, grace_sec=1)

    assert sent == []


def test_a_successful_run_yields_models_and_keeps_its_roots(
    cfg: config.Config, log_path: Path
) -> None:
    calls = _popen([json.dumps(_RECORD).encode() + b"\n"], 0)
    roots = evaluate.gc_roots_dir(cfg, COMMIT)

    produced = list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))

    assert len(produced) == 1
    record = produced[0]
    assert isinstance(record, models.JobSuccess)
    assert record.out_path == _RECORD["outputs"]["out"]  # type: ignore[index]
    assert roots.is_dir()
    assert str(roots) in calls[0]


def test_an_aggregate_record_is_classified_as_a_failure(
    cfg: config.Config, log_path: Path
) -> None:
    """Check that a record with `error` and `drvPath` is a `JobError`."""
    _popen([json.dumps(_AGGREGATE).encode() + b"\n"], 0)

    produced = list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))

    assert [type(record) for record in produced] == [models.JobError]


class AbsentCase(NamedTuple):
    error: str
    fatal: bool
    absent: bool


#: The error of nix-eval-jobs for `wks-aaa-owned`, which the evaluated
#: attribute set does not have, with the token `ABSENT_TOKEN`.
_ABSENT_ERROR = (DATA / "absent-error.txt").read_text()

_ABSENT_CASES: dict[str, AbsentCase] = {
    "absent": AbsentCase(error=_ABSENT_ERROR, fatal=False, absent=True),
    "token-of-another-run": AbsentCase(
        error=_ABSENT_ERROR.replace(ABSENT_TOKEN, "f" * len(ABSENT_TOKEN)),
        fatal=False,
        absent=False,
    ),
    "another-machine": AbsentCase(
        error=_ABSENT_ERROR.replace(MACHINES[1], MACHINES[0]),
        fatal=False,
        absent=False,
    ),
    "message-before-the-last-line": AbsentCase(
        error=f"{_ABSENT_ERROR}\n       error: attribute 'config' missing",
        fatal=False,
        absent=False,
    ),
    "fatal": AbsentCase(error=_ABSENT_ERROR, fatal=True, absent=False),
}


@pytest.mark.parametrize(
    "error, fatal, absent",
    tuple(_ABSENT_CASES.values()),
    ids=tuple(_ABSENT_CASES),
)
def test_only_the_error_of_this_run_for_its_machine_is_an_absent_machine(
    cfg: config.Config, log_path: Path, error: str, fatal: bool, absent: bool
) -> None:
    record = {"attr": MACHINES[1], "error": error, "fatal": fatal}
    expect(secrets).token_hex.with_args(evaluate.ABSENT_TOKEN_BYTES).and_return(
        ABSENT_TOKEN
    ).once()
    _popen([json.dumps(record).encode() + b"\n"], 0)

    produced = list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))

    expected = evaluate.Absent(machine=MACHINES[1])
    assert [record == expected for record in produced] == [absent]


def test_a_failed_run_carries_the_end_of_its_log(
    cfg: config.Config, log_path: Path
) -> None:
    """Check that the error quotes this run, and not an earlier run."""
    log_path.write_text(
        f"{evaluate.RUN_HEADER}earlier\nerror: from the run before\n"
        f"{evaluate.RUN_HEADER}this one\n"
        "error: flake 'git+ssh://…' requires lock file changes\n"
    )
    _popen([], 1)

    with pytest.raises(evaluate.EvaluationError) as raised:
        list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))

    assert "requires lock file changes" in str(raised.value)
    assert "from the run before" not in str(raised.value)


def test_the_tail_of_a_long_log_is_whole_lines(tmp_path: Path) -> None:
    path = tmp_path / "long.log"
    path.write_text("".join(f"line {index:05}\n" for index in range(5000)))

    tail = evaluate.stderr_tail(path, budget=100)

    assert tail.splitlines()[-1] == "line 04999"
    assert all(line.startswith("line ") for line in tail.splitlines())
    assert len(tail.encode()) <= 100


def test_the_source_is_read_with_the_evaluations_lock_rules(
    cfg: config.Config,
) -> None:
    """Check that `nix flake metadata` locks as nix-eval-jobs does."""
    seen: list[list[str]] = []

    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=0,
            stdout=json.dumps({"path": f"/nix/store/{'e' * 32}-source"}),
            stderr="",
        )

    expect(subprocess).run.and_return_result_of(run).once()
    evaluate.source_path(cfg, REF, COMMIT)

    assert "--no-update-lock-file" in seen[0]
    assert "--no-use-registries" in seen[0]


def test_roots_go_with_their_record_and_not_before(
    cfg: config.Config,
) -> None:
    """Check that only the commits in `keep` keep their roots."""
    for commit in ("a" * 40, "b" * 40):
        evaluate.gc_roots_dir(cfg, commit).mkdir(parents=True)
        (evaluate.gc_roots_dir(cfg, commit) / "x.drv").touch()

    evaluate.prune_gc_roots(cfg, keep={"a" * 40})

    assert evaluate.gc_roots_dir(cfg, "a" * 40).is_dir()
    assert not evaluate.gc_roots_dir(cfg, "b" * 40).exists()


def test_a_line_that_is_not_json_kills_the_process(
    cfg: config.Config, log_path: Path
) -> None:
    sent = _signals(times=1)
    _popen([b"not json\n"], 0)
    with pytest.raises(evaluate.EvaluationError, match="not JSON"):
        list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))
    assert sent == [(_FakeProcess.PID, signal.SIGTERM)]


def test_a_record_that_is_json_and_not_a_record_kills_it_too(
    cfg: config.Config, log_path: Path
) -> None:
    """Check that a record with no `drvPath` and no `error` is refused."""
    sent = _signals(times=1)
    _popen([json.dumps({"attr": "x"}).encode() + b"\n"], 0)
    with pytest.raises(evaluate.EvaluationError, match="cannot read"):
        list(evaluate.run(cfg, REF, COMMIT, MACHINES, log_path))
    assert sent == [(_FakeProcess.PID, signal.SIGTERM)]


def test_dropping_roots_that_are_gone_is_not_an_error(
    tmp_path: Path,
) -> None:
    evaluate.drop_gc_roots(tmp_path / "never-existed")


def test_the_select_expression_names_exactly_the_machines_asked_for() -> None:
    expression = evaluate.select_expression(MACHINES, ABSENT_TOKEN)
    names = "\n".join(f'    "{machine}"' for machine in MACHINES)
    assert f"  machines = [\n{names}\n  ];" in expression
    assert "value = mkJob name" in expression


def test_the_select_expression_throws_for_an_absent_machine() -> None:
    expression = evaluate.select_expression(MACHINES, ABSENT_TOKEN)
    message = evaluate.absent_message(ABSENT_TOKEN, "${machine}")

    assert "if !(c ? ${machine}) then throwAbsent machine else" in expression
    assert f'throw "{message}";' in expression
    assert message in _ABSENT_ERROR


def test_each_toplevel_carries_its_vars_metadata(cfg: config.Config) -> None:
    """Check that each toplevel has its guarded vars metadata.

    The metadata uses `builtins.tryEval`, thus a `throw` in the generators
    of a machine does not stop the evaluation of its toplevel.
    """
    argv = evaluate.argv(cfg, REF, COMMIT, MACHINES, ABSENT_TOKEN)
    select = argv[argv.index("--select") + 1]
    job = (
        "    let cfg = c.${machine}.config;\n"
        "    in cfg.system.build.toplevel // {\n"
        f"      {evaluate.VARS_ATTRIBUTE} = getVarsMetadata cfg;\n"
        f"      {evaluate.MACHINES_ATTRIBUTE} = builtins.attrNames c;\n"
        "    };\n"
    )
    assert job in select
    assert select.count("builtins.tryEval") == 1
    assert argv[argv.index("--apply") + 1] == evaluate.APPLY_EXPRESSION


def test_an_error_in_a_job_quotes_only_short_lines() -> None:
    """Check that the long line is not next to a line of `mkJob`.

    Nix quotes the line of an error and the lines before and after it. A
    long quote pushes the cause of the error out of the message.
    """
    lines = evaluate.select_expression(MACHINES, ABSENT_TOKEN).splitlines()
    long = [n for n, line in enumerate(lines) if len(line) > 120]
    job = [n for n, line in enumerate(lines) if "cfg;" in line]

    assert len(long) == 1
    assert "builtins.tryEval" in lines[long[0]]
    assert long[0] - max(job) > 1


class ExtraValueCase(NamedTuple):
    extra_value: object
    vars_metadata: object
    commit_machines: frozenset[str] | None


_EXTRA_VALUE_CASES: dict[str, ExtraValueCase] = {
    "vars-and-machines": ExtraValueCase(
        extra_value={"vars": {"ok": False}, "machines": list(MACHINES)},
        vars_metadata={"ok": False},
        commit_machines=frozenset(MACHINES),
    ),
    "no-extra-value": ExtraValueCase(
        extra_value=None, vars_metadata=None, commit_machines=None
    ),
    "machines-that-are-not-a-list": ExtraValueCase(
        extra_value={"vars": {"ok": False}, "machines": "nsrv-aaa-shared"},
        vars_metadata={"ok": False},
        commit_machines=None,
    ),
    "a-name-that-is-not-a-string": ExtraValueCase(
        extra_value={"vars": {"ok": False}, "machines": ["nsrv-aaa-shared", 1]},
        vars_metadata={"ok": False},
        commit_machines=None,
    ),
}


@pytest.mark.parametrize(
    "extra_value, vars_metadata, commit_machines",
    tuple(_EXTRA_VALUE_CASES.values()),
    ids=tuple(_EXTRA_VALUE_CASES),
)
def test_the_extra_value_gives_the_vars_metadata_and_the_machines(
    extra_value: object,
    vars_metadata: object,
    commit_machines: frozenset[str] | None,
) -> None:
    record = models.parse_record({**_RECORD, "extraValue": extra_value})

    assert isinstance(record, models.JobSuccess)
    assert record.vars_metadata == vars_metadata
    assert record.commit_machines == commit_machines


def test_the_flake_reference_asks_for_every_ref(cfg: config.Config) -> None:
    """Check that the flake URL has `allRefs=1`, `ref` and `rev`.

    Without `allRefs=1`, nix fetches the bare commit, and the git server
    refuses an object that it does not advertise.
    """
    flake = argv_flake(evaluate.argv(cfg, REF, COMMIT, MACHINES, ABSENT_TOKEN))
    assert "allRefs=1" in flake
    assert f"ref={REF}" in flake
    assert f"rev={COMMIT}" in flake
    assert flake.endswith(f"#{cfg.flake_attr}")


def argv_flake(argv: list[str]) -> str:
    """Return the argument of `--flake`."""
    return argv[argv.index("--flake") + 1]


def test_the_sleep_lock_wraps_the_subprocess(cfg: config.Config) -> None:
    """Check that `systemd-inhibit` runs the full nix-eval-jobs command."""
    argv = evaluate.argv(cfg, REF, COMMIT, MACHINES, ABSENT_TOKEN)
    awake = cfg.model_copy(update={"inhibit_sleep": False})
    command = evaluate.argv(awake, REF, COMMIT, MACHINES, ABSENT_TOKEN)

    assert command[0] == "nix-eval-jobs"
    start = argv.index("nix-eval-jobs")
    assert argv[0] == "systemd-inhibit"
    assert "--what=sleep" in argv[1:start]
    # `systemd-inhibit` stops at the first argument that is not an option.
    # Thus each argument before the command must be an option.
    assert all(option.startswith("--") for option in argv[1:start])
    assert argv[start:] == command
