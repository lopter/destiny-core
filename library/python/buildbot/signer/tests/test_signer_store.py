# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the forced command on the build host, and for its client.

The client must never report a failure as a missing record.
"""

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import pytest
from clan_destiny.buildbot.common import records
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.signer import build_host, config, store

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
SOURCE = f"/nix/store/{'1' * 32}-source"
TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-nsrv-aaa-shared-25.11"
NIX_DAEMON = Path("/nix/store/0000-nix/bin/nix-daemon")

HOST = config.BuildHost.model_validate_json(
    """{
        "host": "wks-aaa-builder.example.invalid",
        "user": "clan-signer-store",
        "identityPath": "/run/secrets/signer-build-host-key",
        "knownHostsPath": "/etc/ssh/ssh_known_hosts"
    }"""
)


class Exec(Exception):
    """Raised in place of `execv`."""

    def __init__(self, path: str, argv: list[str]) -> None:
        super().__init__(path, argv)
        self.path = path
        self.argv = argv


def _execv(path: str, argv: list[str]) -> NoReturn:
    raise Exec(path, argv)


@pytest.fixture
def records_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "evaluations"
    records.Store(directory).add(
        commit=COMMIT,
        ref="refs/heads/wip",
        source_path=SOURCE,
        machine="nsrv-aaa-shared",
        toplevel=TOPLEVEL,
    )
    return directory


def _dispatch(
    original_command: str | None, records_dir: Path
) -> tuple[int, bytes, str]:
    stdout = io.BytesIO()
    stderr = io.StringIO()
    status = store.dispatch(
        original_command,
        records_dir=records_dir,
        nix_daemon=NIX_DAEMON,
        stdout=stdout,
        stderr=stderr,
        execv=_execv,
    )
    return status, stdout.getvalue(), stderr.getvalue()


def test_an_ssh_ng_session_becomes_the_pinned_daemon(
    records_dir: Path,
) -> None:
    with pytest.raises(Exec) as caught:
        _dispatch("nix-daemon --stdio", records_dir)
    assert caught.value.path == str(NIX_DAEMON)
    assert caught.value.argv == ["nix-daemon", "--stdio"]


@pytest.mark.parametrize(
    "original_command",
    [
        None,
        "",
        "nix-daemon",
        # An `ssh-ng` store with `remote-store` sends this. It lets the
        # caller select the store.
        "nix-daemon --stdio --store /tmp/elsewhere",
        "nix-daemon  --stdio",
        "nix-store --serve --write",
        "read-record",
        f"read-record {COMMIT} {COMMIT}",
        f"read-record ../{COMMIT}",
        "read-record HEAD",
        "sh -c id",
    ],
)
def test_anything_else_is_refused_and_nothing_runs(
    original_command: str | None, records_dir: Path
) -> None:
    status, stdout, stderr = _dispatch(original_command, records_dir)
    assert status == store.EXIT_REFUSED
    assert stdout == b""
    assert "refused" in stderr


def test_a_record_is_answered_as_the_evaluator_wrote_it(
    records_dir: Path,
) -> None:
    status, stdout, _ = _dispatch(f"read-record {COMMIT}", records_dir)
    assert status == 0
    evaluation = records.Evaluation.model_validate_json(stdout)
    assert evaluation.commit == COMMIT
    assert evaluation.toplevel_for("nsrv-aaa-shared") == TOPLEVEL


def test_no_record_has_its_own_status(records_dir: Path) -> None:
    status, stdout, _ = _dispatch(f"read-record {OTHER_COMMIT}", records_dir)
    assert status == store.EXIT_NO_RECORD
    assert stdout == b""


def _ssh_answers(
    returncode: int, stdout: bytes = b"", stderr: bytes = b""
) -> list[list[str]]:
    captured: list[list[str]] = []

    def validator(command: list[str], **kwargs: object) -> bool:
        captured.append(list(command))
        return kwargs.get("max_stdout") == store.MAX_RECORD_BYTES

    expect(build_host).run_bounded.with_args_validator(validator).and_return(
        build_host.Completed(
            returncode=returncode, stdout=stdout, stderr=stderr
        )
    ).once()
    return captured


def test_the_record_is_read_over_the_signers_own_key() -> None:
    evaluation = records.Evaluation(
        commit=COMMIT,
        sequence=1,
        source_path=SOURCE,
        toplevels={"nsrv-aaa-shared": TOPLEVEL},
    )
    captured = _ssh_answers(0, evaluation.model_dump_json().encode())
    assert build_host.read_record(HOST, COMMIT, timeout_sec=5) == evaluation
    (argv,) = captured
    assert argv[0] == "ssh"
    assert argv[argv.index("-i") + 1] == str(HOST.identity_path)
    assert "StrictHostKeyChecking=yes" in argv
    assert f"UserKnownHostsFile={HOST.known_hosts_path}" in argv
    assert "GlobalKnownHostsFile=/dev/null" in argv
    assert argv[-4:] == [
        f"{HOST.user}@{HOST.host}",
        "--",
        store.READ_RECORD,
        COMMIT,
    ]


def test_a_field_a_newer_evaluator_adds_is_ignored() -> None:
    """Check that the client ignores an unknown field in the record.

    The two hosts can run different versions. The signer compares only
    the commit and the path, thus an unknown field cannot change the
    signature.
    """
    evaluation = records.Evaluation(
        commit=COMMIT,
        sequence=1,
        source_path=SOURCE,
        toplevels={"nsrv-aaa-shared": TOPLEVEL},
    )
    payload = json.loads(evaluation.model_dump_json())
    payload["a_field_from_a_newer_evaluator"] = {"anything": [1, 2]}
    _ssh_answers(0, json.dumps(payload).encode())
    assert build_host.read_record(HOST, COMMIT, timeout_sec=5) == evaluation


def test_no_record_is_none() -> None:
    _ssh_answers(store.EXIT_NO_RECORD)
    assert build_host.read_record(HOST, COMMIT, timeout_sec=5) is None


@pytest.mark.parametrize(
    "returncode, stdout",
    [
        # ssh failed, for example a refused key or an unreachable host.
        (255, b""),
        (store.EXIT_REFUSED, b""),
        (0, b"not json"),
    ],
    ids=["ssh-failed", "refused", "unreadable"],
)
def test_a_failure_is_never_read_as_no_record(
    returncode: int, stdout: bytes
) -> None:
    _ssh_answers(returncode, stdout, b"whatever ssh said")
    with pytest.raises(build_host.Error):
        build_host.read_record(HOST, COMMIT, timeout_sec=5)


@pytest.mark.parametrize(
    "failure",
    [
        build_host.OutputTooLarge("too much"),
        subprocess.TimeoutExpired(["ssh"], 5),
        FileNotFoundError(2, "No such file or directory", "ssh"),
    ],
    ids=["oversized", "timeout", "no-ssh"],
)
def test_a_transport_failure_is_an_error(
    failure: Exception,
) -> None:
    timeout_sec = 5
    expect(build_host).run_bounded.with_args(
        HOST.ssh_command(store.READ_RECORD, COMMIT),
        timeout_sec=timeout_sec,
        max_stdout=store.MAX_RECORD_BYTES,
    ).and_raise(failure).once()
    with pytest.raises(build_host.Error) as caught:
        build_host.read_record(HOST, COMMIT, timeout_sec=timeout_sec)
    assert HOST.host in str(caught.value)


def test_run_bounded_returns_what_the_command_wrote() -> None:
    done = build_host.run_bounded(
        _python(
            "import sys; sys.stdout.write('out'); "
            "sys.stderr.write('err'); sys.exit(3)"
        ),
        timeout_sec=30,
        max_stdout=16,
    )
    assert done == build_host.Completed(
        returncode=3, stdout=b"out", stderr=b"err"
    )


def test_run_bounded_stops_reading_one_byte_past_the_bound() -> None:
    # The command writes 1 GiB. The reader must stop and kill it.
    with pytest.raises(build_host.OutputTooLarge):
        build_host.run_bounded(
            _python(
                "import sys\n"
                "for _ in range(1 << 14):\n"
                "    sys.stdout.buffer.write(b'x' * 65536)\n"
            ),
            timeout_sec=30,
            max_stdout=store.MAX_RECORD_BYTES,
        )


def test_run_bounded_keeps_the_tail_of_standard_error() -> None:
    done = build_host.run_bounded(
        _python("import sys; sys.stderr.write('a' * 100000 + 'the reason')"),
        timeout_sec=30,
        max_stdout=16,
        max_stderr=64,
    )
    assert len(done.stderr) == 64
    assert done.stderr.endswith(b"the reason")


def test_run_bounded_kills_a_command_past_its_deadline() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        build_host.run_bounded(
            _python("import time; time.sleep(60)"),
            timeout_sec=0.5,
            max_stdout=16,
        )


def _python(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


def test_the_record_of_another_commit_is_a_failure() -> None:
    evaluation = records.Evaluation(
        commit=OTHER_COMMIT,
        sequence=1,
        source_path=SOURCE,
        toplevels={"nsrv-aaa-shared": TOPLEVEL},
    )
    _ssh_answers(0, evaluation.model_dump_json().encode())
    with pytest.raises(build_host.Error) as caught:
        build_host.read_record(HOST, COMMIT, timeout_sec=5)
    assert OTHER_COMMIT in str(caught.value)
