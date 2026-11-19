# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the dispatch of a request: the allowed operations, and each
operation. The tests replace `provenance` and the privileged part of
`activate` with doubles.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.deploy_agent import (
    activate,
    config,
    dispatch,
    gcroots,
    protocol,
    provenance,
    signatures,
)

from . import fixtures

DATA = fixtures.DATA

MACHINE = "nsrv-aaa-shared"
#: A machine with an owner, in the zone of `MACHINE`. This host pins its
#: roots, but does not activate its closures.
OTHER_MACHINE = "wks-aaa-owned"
OWNER_KEY = "clan-user-aaa-1"
OWNER_POLICY = "user-aaa"
HASH = "0" * 32
ACTIVATION_UNIT = f"clan-destiny-deploy-{MACHINE}"

#: The operations that the builder key and the master key allow.
BUILDER_KEY = frozenset(
    {
        protocol.Operation.PING,
        protocol.Operation.REGISTER_ROOT,
        protocol.Operation.ADD_SIGNATURES,
    }
)
MASTER_KEY = frozenset({protocol.Operation.PING, protocol.Operation.DEPLOY})


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    """Return the fixture policy, with its roots and its lock in `tmp_path`."""
    payload = json.loads((DATA / "config.json").read_text())
    payload["gcRootsDir"] = str(tmp_path / "gcroots")
    payload["lockPath"] = str(tmp_path / "lock")
    payload["lockWaitSec"] = 0
    return config.Config.model_validate_json(json.dumps(payload))


@pytest.fixture(autouse=True)
def no_root_is_added() -> None:
    """Refuse `nix-store --add-root`. `_symlinks_a_root` overrides this."""
    expect(gcroots).add_root.never()


def _toplevel(machine: str, suffix: str = "25.11") -> str:
    return f"/nix/store/{HASH}-nixos-system-{machine}-{suffix}"


def _request(op: str, machine: str, toplevel: str) -> bytes:
    payload = {
        "v": 1,
        "op": op,
        "machine": machine,
        "toplevel": toplevel,
        "request_id": f"tests/{op}-{machine}",
    }
    return _line(payload)


def _deploy_request(toplevel: str) -> bytes:
    return _line(
        {
            "v": 1,
            "op": "deploy",
            "toplevel": toplevel,
            "action": "switch",
            "request_id": "tests/deploy",
        }
    )


def _line(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode() + b"\n"


def _on_stdin(line: bytes) -> None:
    size = protocol.MAX_REQUEST_BYTES + 1
    expect(sys.stdin.buffer).readline.with_args(size).and_return(line).once()


def _verifies(
    cfg: config.Config, machine: str, toplevel: str, signers: frozenset[str]
) -> None:
    """Make the provenance checks of `toplevel` for `machine` pass, with
    `signers` as the signers."""
    expect(provenance).verify_for_machine.with_args(
        cfg, machine, toplevel
    ).and_return(signers).once()


def _symlinks_a_root() -> None:
    """Replace `nix-store --add-root` with a plain symlink, for one root."""

    def add_root(link: Path, toplevel: str) -> None:
        link.symlink_to(toplevel)

    expect(gcroots).add_root.and_return_result_of(add_root).once()


def _sentinel(captured: str) -> dict[str, Any]:
    """Return the payload of the last reply line in `captured`."""
    for line in reversed(captured.splitlines()):
        if line.startswith("clan-destiny-deploy: "):
            payload: dict[str, Any] = json.loads(
                line[len("clan-destiny-deploy: ") :]
            )
            return payload
    raise AssertionError(f"no result line in {captured!r}")


def test_the_builders_key_cannot_deploy(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent refuses `deploy` from the builder key before any check."""
    _on_stdin(_deploy_request(_toplevel(MACHINE)))
    expect(activate).realise.never()
    expect(provenance).verify.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, BUILDER_KEY)

    captured = capsys.readouterr()
    assert "deploy is not an operation this key may ask for" in (captured.err)


def test_the_masters_key_cannot_register_a_root(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent refuses `register-root` from the master key."""
    _on_stdin(_request("register-root", MACHINE, _toplevel(MACHINE)))
    expect(provenance).verify_for_machine.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, MASTER_KEY)

    captured = capsys.readouterr()
    assert "register-root is not an operation this key may ask for" in (
        captured.err
    )
    assert not gcroots.machine_dir(cfg, MACHINE).exists()


def test_register_root_refuses_a_machine_outside_this_zone(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent refuses a root for a machine that is not in the zone."""
    outside = "nsrv-bbb-owned"
    _on_stdin(_request("register-root", outside, _toplevel(outside)))
    expect(provenance).verify_for_machine.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, BUILDER_KEY)

    captured = capsys.readouterr()
    assert "is not a machine of this host's zone" in captured.err
    assert not gcroots.machine_dir(cfg, outside).exists()


def test_register_root_pins_under_the_named_machines_policy(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """A root for a zone machine uses the keys of that machine.

    The keys of this host accept only the admin policy, thus they refuse
    the closure.
    """
    toplevel = _toplevel(OTHER_MACHINE)
    _on_stdin(_request("register-root", OTHER_MACHINE, toplevel))
    _verifies(
        cfg=cfg,
        machine=OTHER_MACHINE,
        toplevel=toplevel,
        signers=frozenset({OWNER_KEY}),
    )
    _symlinks_a_root()

    dispatch.handle(cfg, BUILDER_KEY)

    result = _sentinel(capsys.readouterr().out)
    assert result["op"] == "register-root"
    assert result["machine"] == OTHER_MACHINE
    assert result["root"] == 1
    assert "generation" not in result
    assert result["signer"] == OWNER_KEY
    assert result["signer_policy"] == OWNER_POLICY
    link = gcroots.machine_dir(cfg, OTHER_MACHINE) / "1"
    assert link.readlink() == Path(toplevel)


def test_ping_reports_the_keys_this_machine_accepts(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ping reply has the accepted keys and the keys of the zone."""
    _on_stdin(_line({"v": 1, "op": "ping"}))

    dispatch.handle(cfg, MASTER_KEY)

    result = _sentinel(capsys.readouterr().out)
    assert result == {
        "machine": MACHINE,
        "op": "ping",
        "accepted_keys": ["clan-admin-1"],
        "zone_accepted_keys": {
            MACHINE: ["clan-admin-1"],
            OTHER_MACHINE: ["clan-admin-1", OWNER_KEY],
        },
    }


def test_a_host_that_roots_nothing_reports_no_zone_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = json.loads((DATA / "config.json").read_text())
    payload["zoneMachines"] = {}
    payload["lockPath"] = str(tmp_path / "lock")
    cfg = config.Config.model_validate_json(json.dumps(payload))
    _on_stdin(_line({"v": 1, "op": "ping"}))

    dispatch.handle(cfg, MASTER_KEY)

    assert _sentinel(capsys.readouterr().out)["zone_accepted_keys"] is None


def test_a_deployment_reports_after_the_activation(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent realises, checks, activates, then writes one reply."""
    toplevel = _toplevel(MACHINE)
    _on_stdin(_deploy_request(toplevel))
    expect(activate).realise.with_args(cfg, toplevel).once()
    expect(provenance).verify.with_args(cfg, toplevel).and_return(
        frozenset({"clan-admin-1"})
    ).once()
    expect(activate).activate.with_args(
        cfg, toplevel, protocol.Action.SWITCH
    ).and_return((42, "25.11.20261022.abc1234")).once()

    dispatch.handle(cfg, MASTER_KEY)

    result = _sentinel(capsys.readouterr().out)
    assert result["op"] == "deploy"
    assert result["generation"] == 42
    assert result["signer_policy"] == "admin"


def test_a_closure_for_another_machine_is_not_even_realised(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The name check runs before the realise, thus nothing is fetched."""
    _on_stdin(_deploy_request(_toplevel(OTHER_MACHINE)))
    expect(activate).realise.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, MASTER_KEY)

    assert "Authorization failed" in capsys.readouterr().err


def test_a_second_deployment_is_refused(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent refuses a deployment while an earlier unit still runs.

    The earlier agent exited, thus the file lock is free. The running
    unit refuses the deployment.
    """
    toplevel = _toplevel(MACHINE)
    _on_stdin(_deploy_request(toplevel))
    expect(activate).realise.with_args(cfg, toplevel).and_return(None).once()
    expect(provenance).verify.with_args(cfg, toplevel).and_return(
        frozenset({"clan-admin-1"})
    ).once()
    expect(activate).read_generation_label.with_args(toplevel).and_return(
        "25.11"
    ).once()
    expect(activate).unit_is_running.with_args(ACTIVATION_UNIT).and_return(
        True
    ).once()
    expect(activate).run_unit.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, MASTER_KEY)

    captured = capsys.readouterr()
    assert "still running from an earlier deployment" in captured.err
    assert "clan-destiny-deploy: " not in captured.out


def test_a_deployment_waits_for_an_earlier_unit_to_finish(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A deployment waits for an earlier unit that stops in time.

    The test makes `sleep` return at once. The unit runs for two polls,
    then stops.
    """
    payload = json.loads((DATA / "config.json").read_text())
    payload["gcRootsDir"] = str(tmp_path / "gcroots")
    payload["lockPath"] = str(tmp_path / "lock")
    payload["lockWaitSec"] = 60
    cfg = config.Config.model_validate_json(json.dumps(payload))
    toplevel = _toplevel(MACHINE)
    _on_stdin(_deploy_request(toplevel))
    polls = (True, True, False)
    # One sleep between two polls.
    expect(time).sleep.with_args(activate._POLL_SEC).and_return(None).exactly(
        len(polls) - 1
    )
    running = iter(polls)
    expect(activate).unit_is_running.with_args(
        ACTIVATION_UNIT
    ).and_return_result_of(lambda unit: next(running)).exactly(len(polls))
    expect(activate).realise.with_args(cfg, toplevel).and_return(None).once()
    expect(provenance).verify.with_args(cfg, toplevel).and_return(
        frozenset({"clan-admin-1"})
    ).once()
    expect(activate).read_generation_label.with_args(toplevel).and_return(
        "25.11"
    ).once()
    runs_the_activation = fixtures.is_activation_unit(
        unit=ACTIVATION_UNIT, toplevel=toplevel, action=protocol.Action.SWITCH
    )
    expect(activate).run_unit.with_args_validator(
        runs_the_activation
    ).and_return(0).once()
    expect(activate).current_generation.and_return(43).once()

    dispatch.handle(cfg, MASTER_KEY)

    captured = capsys.readouterr()
    assert "waiting up to 60s for clan-destiny-deploy-" in captured.err
    assert _sentinel(captured.out)["generation"] == 43


UNIT = f"/nix/store/{'2' * 32}-unit-sshd.service"
ADMIN_SIG = "clan-admin-1:" + "A" * 86 + "=="


def _path_info(path: str, *, ca: bool = False) -> signatures.PathInfo:
    return signatures.PathInfo(
        path=path,
        nar_hash="sha256-" + "A" * 43 + "=",
        nar_size=1,
        references=(),
        signatures=(),
        content_addressed=ca,
    )


def _add_signatures_request(machine: str, toplevel: str) -> bytes:
    return _line(
        {
            "v": 1,
            "op": "add-signatures",
            "machine": machine,
            "toplevel": toplevel,
            "signatures": {UNIT: [ADMIN_SIG]},
            "request_id": f"tests/add-signatures-{machine}",
        }
    )


def test_add_signatures_adds_what_verifies_and_reports_the_rest(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent adds the accepted signatures, and reports the refused
    ones without failing the request."""
    toplevel = _toplevel(OTHER_MACHINE)
    closure = {toplevel: _path_info(toplevel), UNIT: _path_info(UNIT)}
    _on_stdin(_add_signatures_request(OTHER_MACHINE, toplevel))
    expect(signatures).read_closure.with_args(toplevel).and_return(
        closure
    ).once()
    keys = signatures.public_keys(cfg.integrity_public_keys())
    expect(signatures).check.with_args(
        closure[UNIT], ADMIN_SIG, keys
    ).and_return("does not verify").once()
    expect(signatures).add.with_args(closure, {}).and_return(0).once()

    dispatch.handle(cfg, BUILDER_KEY)

    result = _sentinel(capsys.readouterr().out)
    assert result == {
        "machine": OTHER_MACHINE,
        "op": "add-signatures",
        "added": 0,
        "refused": [
            {
                "path": UNIT,
                "key_name": "clan-admin-1",
                "reason": "does not verify",
            }
        ],
        # The request has no entry for the toplevel.
        "unsigned": [toplevel],
    }


def test_the_masters_key_cannot_add_signatures(
    cfg: config.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    _on_stdin(_add_signatures_request(MACHINE, _toplevel(MACHINE)))
    expect(signatures).read_closure.never()
    expect(signatures).add.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, MASTER_KEY)

    assert "add-signatures is not an operation this key may ask for" in (
        capsys.readouterr().err
    )


class _RefusedWhole(NamedTuple):
    machine: str
    toplevel: str
    closure: dict[str, signatures.PathInfo] | None
    error: str


_REFUSED_WHOLE: dict[str, _RefusedWhole] = {
    "machine-outside-the-zone": _RefusedWhole(
        machine="nsrv-bbb-owned",
        toplevel=_toplevel("nsrv-bbb-owned"),
        closure=None,
        error="is not a machine of this host's zone",
    ),
    "toplevel-of-another-machine": _RefusedWhole(
        machine=OTHER_MACHINE,
        toplevel=_toplevel(MACHINE),
        closure=None,
        error="is not a system closure for",
    ),
    "content-addressed-toplevel": _RefusedWhole(
        machine=OTHER_MACHINE,
        toplevel=_toplevel(OTHER_MACHINE),
        closure={
            _toplevel(OTHER_MACHINE): _path_info(
                _toplevel(OTHER_MACHINE), ca=True
            )
        },
        error="is content addressed",
    ),
}


@pytest.mark.parametrize(
    "machine, toplevel, closure, error",
    tuple(_REFUSED_WHOLE.values()),
    ids=tuple(_REFUSED_WHOLE),
)
def test_add_signatures_refuses_a_request_whole(
    cfg: config.Config,
    capsys: pytest.CaptureFixture[str],
    machine: str,
    toplevel: str,
    closure: dict[str, signatures.PathInfo] | None,
    error: str,
) -> None:
    _on_stdin(_add_signatures_request(machine, toplevel))
    read = expect(signatures).read_closure
    if closure is None:
        read.never()
    else:
        read.with_args(toplevel).and_return(closure).once()
    expect(signatures).add.never()

    with pytest.raises(SystemExit):
        dispatch.handle(cfg, BUILDER_KEY)

    assert error in capsys.readouterr().err
