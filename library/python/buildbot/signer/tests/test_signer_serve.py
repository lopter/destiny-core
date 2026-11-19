# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the checks of the forced command before it signs.

Each refusal must occur before `sign.sign`, thus `expect(...).never()`
checks it. The accepted cases replace `subprocess`, and check the key
files and the store that `nix store sign` gets.
"""

import io
import json
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import pytest
from clan_destiny.buildbot.common import records, refs, wire
from clan_destiny.buildbot.common.protocol import signer as protocol
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.signer import build_host, config, serve, sign

DATA = Path(__file__).parent / "data"

#: A machine in the `machines` of the `admin` row, and a machine outside.
IN_SCOPE = "nsrv-aaa-shared"
OUT_OF_SCOPE = "nsrv-bbb-owned"

REF = "refs/heads/wip"
#: A reference of the row that does not cover `IN_SCOPE`.
OWNED_REF = "refs/heads/owner-b/wip"
UNCOVERED_REF = "refs/heads/main"
COMMIT = "a" * 40
MOVED_COMMIT = "b" * 40
TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-{IN_SCOPE}-25.11"
OTHER_TOPLEVEL = f"/nix/store/{'9' * 32}-nixos-system-{IN_SCOPE}-25.11"
SOURCE = f"/nix/store/{'1' * 32}-source"

#: The result of a successful `nix store sign`.
_SIGNED: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(
    args=(), returncode=0, stdout="", stderr=""
)


@dataclass(frozen=True)
class Case:
    ref: str
    machine: str
    toplevel: str
    #: The commit of the reference when the request arrives. None: the
    #: signer refuses before it resolves the reference.
    resolves_to: str | None
    expected_error: str


_CASES: dict[str, Case] = {
    "a-reference-no-policy-covers": Case(
        ref=UNCOVERED_REF,
        machine=IN_SCOPE,
        toplevel=TOPLEVEL,
        resolves_to=None,
        expected_error="belongs to no signing policy",
    ),
    "machine-outside-the-selected-policy": Case(
        ref=OWNED_REF,
        machine=IN_SCOPE,
        toplevel=TOPLEVEL,
        resolves_to=None,
        expected_error="may not sign for",
    ),
    "both-outside": Case(
        ref=UNCOVERED_REF,
        machine=OUT_OF_SCOPE,
        toplevel=TOPLEVEL,
        # The error names only the reference. A machine name can show the
        # scope of a policy to a caller outside it.
        resolves_to=None,
        expected_error="belongs to no signing policy",
    ),
    # A push occurred during the build, and the new commit has no
    # evaluation.
    "the-reference-moved-under-the-build": Case(
        ref=REF,
        machine=IN_SCOPE,
        toplevel=TOPLEVEL,
        resolves_to=MOVED_COMMIT,
        expected_error="no evaluation of that commit is on record",
    ),
    "a-path-the-evaluation-did-not-produce": Case(
        ref=REF,
        machine=IN_SCOPE,
        toplevel=OTHER_TOPLEVEL,
        resolves_to=COMMIT,
        expected_error="is not the toplevel",
    ),
}


class Accepted(NamedTuple):
    ref: str
    machine: str
    key_name: str


_ACCEPTED: dict[str, Accepted] = {
    "shared": Accepted(
        ref=REF,
        machine=IN_SCOPE,
        key_name="clan-admin-1",
    ),
    "owner-a": Accepted(
        ref="refs/heads/owner-a/feature",
        machine="wks-aaa-owned",
        key_name="clan-user-owner-a-1",
    ),
    "owner-b": Accepted(
        ref=OWNED_REF,
        machine=OUT_OF_SCOPE,
        key_name="clan-user-owner-b-1",
    ),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    assert isinstance(request.param, Case)
    return request.param


@pytest.fixture
def keys_dir(tmp_path: Path) -> Path:
    """Return the directory of the key files."""
    directory = tmp_path / "secrets"
    directory.mkdir()
    return directory


@pytest.fixture
def cfg(keys_dir: Path) -> config.Config:
    """Return the table with three policies, and create its key files."""
    return _table_from(DATA / "signer-config.json", keys_dir=keys_dir)


def test_every_refusal_happens_before_anything_is_signed(
    case: Case, cfg: config.Config
) -> None:
    expect(sign).sign.never()
    _resolves_to(cfg, case.ref, case.resolves_to)
    _recorded(read=case.resolves_to is not None)
    status, response = _handle(
        cfg, _request(case.ref, case.machine, case.toplevel)
    )
    assert isinstance(response, protocol.Failure)
    assert case.expected_error in response.error
    assert status == protocol.EXIT_REFUSED


def test_a_table_two_policies_overlap_in_never_serves(
    keys_dir: Path,
) -> None:
    """Check that a table with overlapping rules does not load.

    The signer must refuse it, because the master is not trusted.
    """
    with pytest.raises(ValueError) as caught:
        _table_from(DATA / "signer-config-overlapping.json", keys_dir=keys_dir)
    assert "admin" in str(caught.value)
    assert "user-owner-a" in str(caught.value)


def test_a_disabled_policy_is_refused_and_the_others_still_sign(
    cfg: config.Config,
) -> None:
    """Check that a missing key file disables only its row.

    The test deletes the key file, because `select` checks the files on
    each request.
    """
    revoked = cfg.select(REF)
    revoked_key = revoked.secret_key_paths[0]
    revoked_key.unlink()
    expect(sign).sign.with_args(
        cfg=cfg,
        policy=cfg.select(OWNED_REF),
        toplevel=_toplevel_of(OUT_OF_SCOPE),
    ).once()
    _resolves_to(cfg, OWNED_REF, COMMIT)
    _recorded(read=True)

    _, refused = _handle(cfg, _request(REF, IN_SCOPE, TOPLEVEL))
    assert isinstance(refused, protocol.Failure)
    assert "admin" in refused.error
    assert str(revoked_key) in refused.error

    status, accepted = _handle(
        cfg,
        _request(OWNED_REF, OUT_OF_SCOPE, _toplevel_of(OUT_OF_SCOPE)),
    )
    assert isinstance(accepted, protocol.SignDone)
    assert status == protocol.EXIT_SIGNED


@pytest.mark.parametrize(
    "ref, machine, key_name",
    tuple(_ACCEPTED.values()),
    ids=tuple(_ACCEPTED),
)
def test_the_key_files_are_the_selected_rows_and_no_others(
    cfg: config.Config, ref: str, machine: str, key_name: str
) -> None:
    """Check that `nix store sign` gets the key files of the selected row.

    The accepted cases also show that the refusals are not vacuous.
    """
    selected = cfg.select(ref)
    captured = _captured_commands(times=1)
    _resolves_to(cfg, ref, COMMIT)
    _recorded(read=True)
    toplevel = _toplevel_of(machine)
    _, response = _handle(cfg, _request(ref, machine, toplevel))
    assert isinstance(response, protocol.SignDone)
    assert response.commit == COMMIT
    assert response.key_names == (key_name,)
    assert [_key_file_of(argv) for argv in captured] == [
        str(path) for path in selected.secret_key_paths
    ]
    assert [argv[-1] for argv in captured] == [toplevel]


def test_a_policy_in_rotation_signs_with_both_keys_and_no_third(
    keys_dir: Path,
) -> None:
    """Check that a policy in rotation signs with its two keys only."""
    rotating = _table_from(
        DATA / "signer-config-rotation.json", keys_dir=keys_dir
    )
    selected = rotating.select(REF)
    assert len(selected.secret_key_paths) == 2
    captured = _captured_commands(times=2)
    _resolves_to(rotating, REF, COMMIT)
    _recorded(read=True)
    _, response = _handle(rotating, _request(REF, IN_SCOPE, TOPLEVEL))
    assert isinstance(response, protocol.SignDone)
    assert response.key_names == selected.key_names
    assert [_key_file_of(argv) for argv in captured] == [
        str(path) for path in selected.secret_key_paths
    ]
    neighbours = {
        str(path)
        for row in rotating.policies
        if row.policy_name != selected.policy_name
        for path in row.secret_key_paths
    }
    assert not neighbours & {_key_file_of(argv) for argv in captured}


def test_the_store_signed_in_is_the_one_this_signer_reaches(
    cfg: config.Config,
) -> None:
    """Check that the store and the ssh options come from the config.

    `nix store sign` signs what the store gives, thus the caller must not
    select the store.
    """
    environments: list[dict[str, str]] = []
    captured = _captured_commands(times=1, environments=environments)
    _resolves_to(cfg, REF, COMMIT)
    _recorded(read=True)
    _, response = _handle(cfg, _request(REF, IN_SCOPE, TOPLEVEL))
    assert isinstance(response, protocol.SignDone)
    (argv,) = captured
    (environment,) = environments
    host = cfg.build_host
    assert argv[argv.index("--store") + 1] == (
        f"ssh-ng://{host.user}@{host.host}"
    )
    # Split the options as nix does, to find a quoting error.
    options = shlex.split(environment["NIX_SSHOPTS"])
    assert options[options.index("-i") + 1] == str(host.identity_path)
    assert "StrictHostKeyChecking=yes" in options
    assert f"UserKnownHostsFile={host.known_hosts_path}" in options
    assert "GlobalKnownHostsFile=/dev/null" in options


def test_a_slow_signature_gives_the_time_that_was_left(
    cfg: config.Config,
) -> None:
    """The message gives the time left for the key, not the full budget."""
    key_file = Path("/run/secrets/key")
    time_left_sec = 12.0

    def signs_in_the_time_left(
        command: Sequence[str], **kwargs: object
    ) -> bool:
        return (
            str(key_file) in command
            and TOPLEVEL in command
            and kwargs.get("timeout") == time_left_sec
        )

    expect(subprocess).run.with_args_validator(
        signs_in_the_time_left
    ).and_raise(subprocess.TimeoutExpired(["nix"], time_left_sec)).once()
    with pytest.raises(
        sign.SigningError,
        match=f"the 12 seconds left of {cfg.sign_timeout_sec}",
    ):
        sign._sign_with(
            cfg=cfg,
            key_file=key_file,
            toplevel=TOPLEVEL,
            timeout_sec=time_left_sec,
        )


def test_a_request_cannot_name_a_store(cfg: config.Config) -> None:
    """Check that an unknown `store` field causes a refusal.

    If the signer ignored the field, the caller can think that it
    selected the store.
    """
    expect(sign).sign.never()
    line = json.dumps(
        {
            "v": 1,
            "op": "sign",
            "ref": REF,
            "machine": IN_SCOPE,
            "toplevel": TOPLEVEL,
            "store": "unix:///tmp/somebody-elses-daemon",
        }
    ).encode()
    status, response = _handle(cfg, line + b"\n")
    assert isinstance(response, protocol.Failure)
    assert "could not decode request" in response.error
    assert status == protocol.EXIT_REFUSED


def test_a_request_past_the_bound_is_refused_unread(
    cfg: config.Config,
) -> None:
    """Check that a request longer than the limit is not decoded."""
    expect(protocol).decode_request.never()
    expect(sign).sign.never()
    status, response = _handle(cfg, b"x" * (wire.MAX_REQUEST_BYTES + 1))
    assert isinstance(response, protocol.Failure)
    assert "longer than" in response.error
    assert status == protocol.EXIT_REFUSED


def test_a_moved_reference_that_leaves_the_machine_alone_signs(
    cfg: config.Config,
) -> None:
    """Check that a moved reference signs if the path did not change.

    The answer names the commit that the signer resolved.
    """
    captured = _captured_commands(times=1)
    _resolves_to(cfg, REF, MOVED_COMMIT)
    moved = records.Evaluation(
        commit=MOVED_COMMIT,
        sequence=2,
        source_path=SOURCE,
        toplevels={IN_SCOPE: TOPLEVEL},
    )
    expect(build_host).read_record.with_args(
        cfg.build_host, MOVED_COMMIT, timeout_sec=cfg.record_timeout_sec
    ).and_return(moved).once()
    _, response = _handle(cfg, _request(REF, IN_SCOPE, TOPLEVEL))
    assert isinstance(response, protocol.SignDone)
    assert response.commit == MOVED_COMMIT
    assert [argv[-1] for argv in captured] == [TOPLEVEL]


def test_a_request_of_exactly_the_bound_is_read(cfg: config.Config) -> None:
    """Check that a request at the limit, with its newline, is decoded.

    The test pads the JSON with spaces. The refusal for the path shows
    that the signer decoded the request.
    """
    expect(sign).sign.never()
    _resolves_to(cfg, REF, COMMIT)
    _recorded(read=True)
    body = _request(REF, IN_SCOPE, OTHER_TOPLEVEL).rstrip(b"\n")
    padded = body[:-1] + b" " * (wire.MAX_REQUEST_BYTES - len(body)) + b"}"
    assert len(padded) == wire.MAX_REQUEST_BYTES
    status, response = _handle(cfg, padded + b"\n")
    assert isinstance(response, protocol.Failure)
    assert "is not the toplevel" in response.error
    assert status == protocol.EXIT_REFUSED


def test_a_machine_missing_from_the_record_is_refused(
    cfg: config.Config,
) -> None:
    """Check that the signer refuses a machine with no path in the record."""
    expect(sign).sign.never()
    _resolves_to(cfg, REF, COMMIT)
    evaluation = records.Evaluation(
        commit=COMMIT,
        sequence=1,
        source_path=SOURCE,
        toplevels={},
    )
    expect(build_host).read_record.with_args(
        cfg.build_host, COMMIT, timeout_sec=cfg.record_timeout_sec
    ).and_return(evaluation).once()
    status, response = _handle(cfg, _request(REF, IN_SCOPE, TOPLEVEL))
    assert isinstance(response, protocol.Failure)
    assert "has not finished yet" in response.error
    assert status == protocol.EXIT_REFUSED


def test_an_empty_session_is_refused(cfg: config.Config) -> None:
    expect(sign).sign.never()
    status, response = _handle(cfg, b"")
    assert isinstance(response, protocol.Failure)
    assert "no request" in response.error
    assert status == protocol.EXIT_REFUSED


def _table_from(path: Path, *, keys_dir: Path) -> config.Config:
    """Load the table of `path`, and create its key files in `keys_dir`.

    Load from JSON, not from a dict. In strict mode, pydantic accepts a
    path as a string in JSON, but not in a dict.
    """
    payload = json.loads(path.read_text())
    for row in payload["policies"]:
        row["secretKeyPaths"] = [
            str(keys_dir / name) for name in row["keyNames"]
        ]
        for name in row["keyNames"]:
            (keys_dir / name).write_text("not a key\n")
    table = config.Config.model_validate_json(json.dumps(payload))
    table.check_keys()
    return table


def _recorded(*, read: bool) -> None:
    """Record an evaluation of `COMMIT` with all the machines of the table.

    The build host has no record of another commit.

    Args:
        read: If false, expect that the signer does not read the record.
    """
    evaluation = records.Evaluation(
        commit=COMMIT,
        sequence=1,
        source_path=SOURCE,
        toplevels={
            machine: _toplevel_of(machine)
            for machine in (IN_SCOPE, OUT_OF_SCOPE, "wks-aaa-owned")
        },
    )

    def answer(
        host: config.BuildHost, commit: str, *, timeout_sec: float
    ) -> records.Evaluation | None:
        return evaluation if commit == COMMIT else None

    read_record = expect(build_host).read_record.and_return_result_of(answer)
    if read:
        read_record.once()
    else:
        read_record.never()


def _toplevel_of(machine: str) -> str:
    """Return a different toplevel for each machine."""
    return f"/nix/store/{'0' * 32}-nixos-system-{machine}-25.11"


def _captured_commands(
    *, times: int, environments: list[dict[str, str]] | None = None
) -> list[Sequence[str]]:
    """Expect `times` runs of `nix store sign`, and capture the commands.

    The test replaces `subprocess` and not `sign.sign`, thus the real
    command contains the key file. A third run is a third key.

    Args:
        environments: If given, the function adds the environment of each
            run to this list, in order.
    """
    captured: list[Sequence[str]] = []
    expect(subprocess).run.with_args_validator(
        _capture_into(captured, [] if environments is None else environments)
    ).and_return(_SIGNED).exactly(times)
    return captured


def _capture_into(
    captured: list[Sequence[str]], environments: list[dict[str, str]]
) -> Callable[..., bool]:
    def validator(command: Sequence[str], **kwargs: object) -> bool:
        captured.append(list(command))
        environment = kwargs.get("env")
        assert isinstance(environment, dict)
        environments.append(environment)
        return True

    return validator


def _key_file_of(command: Sequence[str]) -> str:
    return command[command.index("--key-file") + 1]


def _resolves_to(cfg: config.Config, ref: str, commit: str | None) -> None:
    """Expect one resolution of `ref` to `commit`, or none."""
    resolve = expect(refs).resolve
    if commit is None:
        resolve.never()
    else:
        resolve.with_args(
            repository=cfg.repository,
            ref=ref,
            timeout_sec=cfg.ls_remote_timeout_sec,
        ).and_return(commit).once()


def _request(ref: str, machine: str, toplevel: str) -> bytes:
    return protocol.SignRequest(
        op=protocol.Operation.SIGN,
        ref=ref,
        machine=machine,
        toplevel=toplevel,
    ).to_line()


def _handle(cfg: config.Config, line: bytes) -> tuple[int, protocol.Response]:
    """Run one session through the real forced command.

    Returns:
        The exit status and the answer. A caller uses the two to tell a
        refusal from a session that did not reach the signer.
    """
    stdout = io.BytesIO()
    status = serve.handle(cfg, io.BytesIO(line), stdout)
    return status, _one_response(stdout.getvalue())


def _one_response(raw: bytes) -> protocol.Response:
    """Decode the one line that the forced command wrote.

    Two lines mean that the signer sent a refusal and an answer.
    """
    lines = raw.splitlines()
    assert len(lines) == 1, f"the signer wrote {len(lines)} line(s)"
    return protocol.decode_response(lines[0])
