# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the vars gate, on a real directory tree.

The generator metadata comes from `data/generators.json`, in the JSON
shape that `nix eval` gives. The tests replace `nix eval` with a double.
"""

import copy
import json
import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.buildbot.vars_gate import gate

#: The data directory of this package. A package uses only its own data.
DATA = Path(__file__).parent / "data"

MACHINE = "nsrv-aaa-shared"
OTHER = "wks-aaa-owned"
FLAKE = "git+ssh://git@git.example/clan?ref=refs/heads/wip&rev=" + "a" * 40
TIMEOUT_SEC = 600.0
MACHINE_KEY = "age1machineaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SECOND_MACHINE_KEY = "age1machinebbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
USER_KEY = "age1useraaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
ADMIN_KEY = "age1adminaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
STRANGER_KEY = "age1strangeraaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
HASH = "sha256-UGxhY2Vob2xkZXItdmFsaWRhdGlvbi1oYXNoLQ="

SHARED_SECRET = "vars/shared/shared-prompted/password"
PER_MACHINE_SECRET = f"vars/per-machine/{MACHINE}/per-machine-cert/key"
PER_MACHINE_DIR = f"vars/per-machine/{MACHINE}/per-machine-cert"

#: A function that changes the good tree and a copy of the metadata.
type Breakage = Callable[[Path, dict[str, Any]], None]


@dataclass(frozen=True)
class Case:
    break_tree: Breakage | None
    #: A part of one expected problem message, or None for no problem.
    problem: str | None


def _generators(metadata: dict[str, Any]) -> dict[str, Any]:
    generators: dict[str, Any] = metadata[MACHINE]["generators"]
    return generators


def _set_header(secret_dir: Path, recipients: Sequence[str]) -> None:
    path = secret_dir / "secret"
    payload = json.loads(path.read_text())
    payload["sops"]["age"] = [{"recipient": r} for r in recipients]
    path.write_text(json.dumps(payload))


def _unlink_shared_secret(source: Path, metadata: dict[str, Any]) -> None:
    (source / SHARED_SECRET / "secret").unlink()


def _drop_machine_symlink(source: Path, metadata: dict[str, Any]) -> None:
    (source / PER_MACHINE_SECRET / "machines" / MACHINE).unlink()


def _add_stranger_to_the_header(source: Path, metadata: dict[str, Any]) -> None:
    _set_header(
        source / PER_MACHINE_SECRET, [MACHINE_KEY, USER_KEY, STRANGER_KEY]
    )


def _shared_secret_not_for_this_machine(
    source: Path, metadata: dict[str, Any]
) -> None:
    """Remove the machine from a shared secret and its header.

    The header and the symlinks agree. Only the access test finds the
    problem, as `machine_has_access` does in clan.
    """
    (source / SHARED_SECRET / "machines" / MACHINE).unlink()
    _set_header(source / SHARED_SECRET, [USER_KEY])


def _per_machine_secret_not_for_this_machine(
    source: Path, metadata: dict[str, Any]
) -> None:
    (source / PER_MACHINE_SECRET / "machines" / MACHINE).unlink()
    _set_header(source / PER_MACHINE_SECRET, [USER_KEY])


def _reach_the_machine_through_a_group(
    source: Path, metadata: dict[str, Any]
) -> None:
    (source / SHARED_SECRET / "machines" / MACHINE).unlink()
    group = source / "sops/groups/all-machines/machines"
    group.mkdir(parents=True)
    (group / MACHINE).symlink_to(source / "sops/machines" / MACHINE)
    (source / SHARED_SECRET / "groups").mkdir()
    (source / SHARED_SECRET / "groups/all-machines").symlink_to(
        source / "sops/groups/all-machines"
    )


def _remove_the_machine_key(source: Path, metadata: dict[str, Any]) -> None:
    (source / "sops/machines" / MACHINE / "key.json").unlink()


def _one_of_two_machine_keys(source: Path, metadata: dict[str, Any]) -> None:
    """Give the machine two keys, and encrypt the secrets to one of them.

    As in clan, one key of the machine in the header gives access.
    """
    machine_dir = source / "sops/machines" / MACHINE
    (machine_dir / "key.json").write_text(
        json.dumps(
            [
                {"publickey": MACHINE_KEY, "type": "age"},
                {"publickey": SECOND_MACHINE_KEY, "type": "age"},
            ]
        )
    )
    # The symlinks now name both keys, thus the equality test fails. Give
    # the machine access through the second key only.
    for secret in (SHARED_SECRET, PER_MACHINE_SECRET):
        (source / secret / "machines" / MACHINE).unlink()
        holder = source / "sops/machines/second-key-holder"
        if not holder.exists():
            holder.mkdir(parents=True)
            (holder / "key.json").write_text(
                json.dumps({"publickey": SECOND_MACHINE_KEY, "type": "age"})
            )
        (source / secret / "machines/second-key-holder").symlink_to(holder)
        _set_header(source / secret, [SECOND_MACHINE_KEY, USER_KEY])


def _undeployed_secret_not_for_this_machine(
    source: Path, metadata: dict[str, Any]
) -> None:
    """Make a secret that the machine does not deploy and cannot decrypt."""
    files = _generators(metadata)["per-machine-cert"]["files"]
    files["key"]["deploy"] = False
    _per_machine_secret_not_for_this_machine(source, metadata)


def _admins_as_a_default_group(source: Path, metadata: dict[str, Any]) -> None:
    metadata[MACHINE]["defaultGroups"] = ["admins"]
    admin = source / "sops/users/admin"
    admin.mkdir(parents=True)
    (admin / "key.json").write_text(
        json.dumps({"publickey": ADMIN_KEY, "type": "age"})
    )
    group = source / "sops/groups/admins/users"
    group.mkdir(parents=True)
    (group / "admin").symlink_to(admin)


def _default_group_in_every_header(
    source: Path, metadata: dict[str, Any]
) -> None:
    """Add a default group to each header, with no symlink to the group."""
    _admins_as_a_default_group(source, metadata)
    for secret in (SHARED_SECRET, PER_MACHINE_SECRET):
        _set_header(source / secret, [MACHINE_KEY, USER_KEY, ADMIN_KEY])


def _default_group_never_encrypted_to(
    source: Path, metadata: dict[str, Any]
) -> None:
    _admins_as_a_default_group(source, metadata)


def _needed_for(phase: str, *, deploy: bool = True) -> Breakage:
    def edit(source: Path, metadata: dict[str, Any]) -> None:
        files = _generators(metadata)["per-machine-cert"]["files"]
        files["key"]["neededFor"] = phase
        files["key"]["deploy"] = deploy
        if not deploy:
            # An undeployed secret is encrypted only to the operator.
            _per_machine_secret_not_for_this_machine(source, metadata)

    return edit


def _remove_the_validation_hash(source: Path, metadata: dict[str, Any]) -> None:
    (source / PER_MACHINE_DIR / gate.VALIDATION_HASH_NAME).unlink()


def _stale_validation_hash(source: Path, metadata: dict[str, Any]) -> None:
    (source / PER_MACHINE_DIR / gate.VALIDATION_HASH_NAME).write_text(
        "sha256-c3RhbGUtaGFzaC1mcm9tLWxhc3QtdGltZS0tLS0=\n"
    )


def _undecodable_validation_hash(
    source: Path, metadata: dict[str, Any]
) -> None:
    (source / PER_MACHINE_DIR / gate.VALIDATION_HASH_NAME).write_bytes(b"\xff")


def _hash_for_a_null_validation(source: Path, metadata: dict[str, Any]) -> None:
    (
        source / "vars/shared/shared-prompted" / gate.VALIDATION_HASH_NAME
    ).write_text(f"{HASH}\n")


def _hash_of_a_generator_without_files(
    source: Path, metadata: dict[str, Any]
) -> None:
    """Add a generator with a validation hash and no files."""
    _generators(metadata)["file-less"] = {
        "share": False,
        "validationHash": HASH,
        "dependencies": [],
        "prompts": {},
        "files": {},
    }


def _unlink_the_age_key(source: Path, metadata: dict[str, Any]) -> None:
    (source / "sops/secrets" / f"{MACHINE}-age.key/secret").unlink()


_CASES: dict[str, Case] = {
    "current": Case(break_tree=None, problem=None),
    "shared-secret-missing": Case(
        break_tree=_unlink_shared_secret, problem="is missing"
    ),
    "per-machine-symlink-missing": Case(
        break_tree=_drop_machine_symlink, problem="still encrypted to"
    ),
    "header-has-an-extra-recipient": Case(
        break_tree=_add_stranger_to_the_header,
        problem="still encrypted to",
    ),
    # This is the most frequent stale state.
    "shared-secret-not-for-this-machine": Case(
        break_tree=_shared_secret_not_for_this_machine,
        problem=f"not encrypted to {MACHINE}",
    ),
    # clan tests access only for shared generators. The gate tests all.
    "per-machine-secret-not-for-this-machine": Case(
        break_tree=_per_machine_secret_not_for_this_machine,
        problem=f"not encrypted to {MACHINE}",
    ),
    "machine-reached-through-a-group": Case(
        break_tree=_reach_the_machine_through_a_group, problem=None
    ),
    "machine-key-missing": Case(
        break_tree=_remove_the_machine_key, problem="names no key"
    ),
    "one-of-two-machine-keys": Case(
        break_tree=_one_of_two_machine_keys, problem=None
    ),
    "undeployed-secret-not-for-this-machine": Case(
        break_tree=_undeployed_secret_not_for_this_machine, problem=None
    ),
    "default-group-in-every-header": Case(
        break_tree=_default_group_in_every_header, problem=None
    ),
    "default-group-never-encrypted-to": Case(
        break_tree=_default_group_never_encrypted_to,
        problem=f"not encrypted to {ADMIN_KEY}",
    ),
    "needed-for-activation": Case(
        break_tree=_needed_for("activation"),
        problem="needed for activation",
    ),
    "needed-for-partitioning": Case(
        break_tree=_needed_for("partitioning"),
        problem="needed for partitioning",
    ),
    "needed-for-activation-and-not-deployed": Case(
        break_tree=_needed_for("activation", deploy=False), problem=None
    ),
    "needed-for-users": Case(break_tree=_needed_for("users"), problem=None),
    "validation-hash-missing": Case(
        break_tree=_remove_the_validation_hash, problem="never been run"
    ),
    "validation-hash-stale": Case(
        break_tree=_stale_validation_hash, problem="does not match"
    ),
    "validation-hash-not-utf-8": Case(
        break_tree=_undecodable_validation_hash, problem="could not read"
    ),
    "hash-without-a-validation": Case(
        break_tree=_hash_for_a_null_validation,
        problem="can never be checked",
    ),
    "generator-without-files": Case(
        break_tree=_hash_of_a_generator_without_files,
        problem=f"per-machine/{MACHINE}/file-less/.validation-hash is missing",
    ),
    "age-key-missing": Case(
        break_tree=_unlink_the_age_key, problem="cannot decrypt"
    ),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    result: Case = request.param
    return result


@pytest.fixture
def metadata() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((DATA / "generators.json").read_text())
    return payload


@pytest.fixture
def good_source(tmp_path: Path, metadata: dict[str, Any]) -> Path:
    """Return a tree in which every rule of the gate holds.

    The tree comes from the metadata, thus each generator of the fixture
    has files.
    """
    root = tmp_path / "source"
    _build_tree(root, metadata)
    return root


@pytest.fixture
def source(case: Case, good_source: Path, metadata: dict[str, Any]) -> Path:
    """Return the good tree, with the change of the case.

    Tests that use `good_source` do not run once for each case.
    """
    if case.break_tree is not None:
        case.break_tree(good_source, metadata)
    return good_source


@pytest.fixture
def nix_eval(metadata: dict[str, Any]) -> list[tuple[list[str], object]]:
    """Replace `subprocess.run` with a double that returns the metadata.

    The double serializes the metadata when the gate calls it. Thus the
    gate sees the changes of the case.

    Returns:
        The argv and the timeout of each call.
    """
    recorded: list[tuple[list[str], object]] = []

    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        recorded.append((list(argv), kwargs.get("timeout")))
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=0,
            stdout=json.dumps(metadata),
            stderr="",
        )

    expect(subprocess).run.and_return_result_of(run).once()
    return recorded


def _check(source: Path, machines: Sequence[str]) -> list[gate.Verdict]:
    return gate.check_machines(
        flake=FLAKE,
        source=source,
        machines=machines,
        timeout_sec=TIMEOUT_SEC,
    )


def test_check_machines(
    case: Case,
    source: Path,
    nix_eval: list[tuple[list[str], object]],
) -> None:
    verdicts = _check(source, [MACHINE])
    assert len(verdicts) == 1
    verdict = verdicts[0]
    assert verdict.machine == MACHINE
    if case.problem is None:
        assert verdict.problems == ()
        assert verdict.ok
        return
    assert not verdict.ok
    assert any(case.problem in problem for problem in verdict.problems), (
        verdict.problems
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_validation_hash_is_a_problem(
    good_source: Path,
    nix_eval: list[tuple[list[str], object]],
) -> None:
    path = good_source / PER_MACHINE_DIR / gate.VALIDATION_HASH_NAME
    path.chmod(0)
    (verdict,) = _check(good_source, [MACHINE])
    assert any("could not read" in problem for problem in verdict.problems), (
        verdict.problems
    )


def test_one_evaluation_covers_every_machine(
    good_source: Path,
    metadata: dict[str, Any],
    nix_eval: list[tuple[list[str], object]],
) -> None:
    """Check that one pure `nix eval` covers all the machines."""
    _second_machine(metadata)
    _check(good_source, [MACHINE, OTHER])
    assert len(nix_eval) == 1
    argv, timeout = nix_eval[0]
    assert argv[:6] == [
        "nix",
        "eval",
        "--json",
        "--no-update-lock-file",
        "--no-use-registries",
        f"{FLAKE}#nixosConfigurations",
    ]
    assert f'"{MACHINE}"' in argv[-1]
    assert f'"{OTHER}"' in argv[-1]
    assert "defaultGroups" in argv[-1]
    assert timeout == TIMEOUT_SEC


def _second_machine(metadata: dict[str, Any], **edits: Any) -> None:
    """Give `OTHER` the shared generator of `MACHINE`, edited."""
    shared = copy.deepcopy(_generators(metadata)["shared-prompted"])
    shared.update(edits)
    metadata[OTHER] = {
        "defaultGroups": [],
        "generators": {"shared-prompted": shared},
    }


def test_one_shared_generator_two_definitions(
    good_source: Path,
    metadata: dict[str, Any],
    nix_eval: list[tuple[list[str], object]],
) -> None:
    """Check that the conflict is on the verdict of both machines."""
    _second_machine(metadata, validationHash=HASH)
    verdicts = {v.machine: v for v in _check(good_source, [MACHINE, OTHER])}
    for machine in (MACHINE, OTHER):
        assert any(
            "defined differently" in problem
            and MACHINE in problem
            and OTHER in problem
            for problem in verdicts[machine].problems
        ), verdicts[machine].problems


def test_one_shared_generator_one_definition(
    good_source: Path,
    metadata: dict[str, Any],
    nix_eval: list[tuple[list[str], object]],
) -> None:
    _second_machine(metadata)
    verdicts = {v.machine: v for v in _check(good_source, [MACHINE, OTHER])}
    assert not any(
        "defined differently" in problem
        for verdict in verdicts.values()
        for problem in verdict.problems
    )
    assert verdicts[MACHINE].ok


def test_a_failed_evaluation_is_not_a_verdict(
    good_source: Path,
) -> None:
    """Check that a failed evaluation raises `GateError`."""

    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=1,
            stdout="",
            stderr="error: flake.lock needs to be updated",
        )

    expect(subprocess).run.and_return_result_of(run).once()
    with pytest.raises(gate.GateError, match="flake.lock"):
        _check(good_source, [MACHINE])


def test_an_evaluation_that_does_not_finish(good_source: Path) -> None:
    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=TIMEOUT_SEC)

    expect(subprocess).run.and_return_result_of(run).once()
    with pytest.raises(gate.GateError, match="did not evaluate within"):
        _check(good_source, [MACHINE])


def _build_tree(root: Path, metadata: dict[str, Any]) -> None:
    """Write a tree in which every rule of the gate holds."""
    machine_dir = root / "sops/machines" / MACHINE
    machine_dir.mkdir(parents=True)
    (machine_dir / "key.json").write_text(
        json.dumps({"publickey": MACHINE_KEY, "type": "age"})
    )
    operator = root / "sops/users/operator"
    operator.mkdir(parents=True)
    (operator / "key.json").write_text(
        json.dumps({"publickey": USER_KEY, "type": "age"})
    )
    for raw in _generators(metadata).values():
        generator = raw
        assert isinstance(generator, dict)
        files = generator["files"]
        assert isinstance(files, dict)
        rel_dir = next(iter(files.values()))["relDir"]
        directory = root / "vars" / rel_dir
        for file_name, spec in files.items():
            file_dir = directory / file_name
            file_dir.mkdir(parents=True, exist_ok=True)
            if not spec["secret"]:
                (file_dir / "value").write_text("not a secret\n")
                continue
            (file_dir / "secret").write_text(
                json.dumps(
                    {
                        "data": "ENC[...]",
                        "sops": {
                            "age": [
                                {"recipient": MACHINE_KEY},
                                {"recipient": USER_KEY},
                            ]
                        },
                    }
                )
            )
            # `clan vars` makes symlinks, and the gate resolves them.
            (file_dir / "machines").mkdir()
            (file_dir / "machines" / MACHINE).symlink_to(machine_dir)
            (file_dir / "users").mkdir()
            (file_dir / "users/operator").symlink_to(operator)
        if generator["validationHash"] is not None:
            (directory / gate.VALIDATION_HASH_NAME).write_text(
                f"{generator['validationHash']}\n"
            )

    age_key = root / "sops/secrets" / f"{MACHINE}-age.key"
    age_key.mkdir(parents=True)
    (age_key / "secret").write_text("ENC[...]\n")


def test_guarded_metadata_is_read_back(metadata: dict[str, Any]) -> None:
    """Check `read_guarded` on the `extraValue` of a nix-eval-jobs job."""
    read = gate.read_guarded({"ok": True, "value": metadata[MACHINE]})
    assert read is not None
    assert set(read.generators) == set(_generators(metadata))
    assert read.default_groups == ()


@pytest.mark.parametrize(
    "payload",
    [{"ok": False}, None, {}, {"ok": True}, {"ok": True, "value": []}],
    ids=["threw", "absent", "empty", "no-value", "not-metadata"],
)
def test_metadata_that_did_not_evaluate_is_no_metadata(
    payload: object,
) -> None:
    assert gate.read_guarded(payload) is None


def test_the_guard_catches_what_try_eval_can() -> None:
    """Check that the guard forces the metadata with `deepSeq`.

    Without `deepSeq`, a deep `throw` escapes `tryEval` and fails the
    evaluation of the machine.
    """
    expression = gate.guarded_metadata('c."m".config')
    assert "builtins.tryEval (builtins.deepSeq m m)" in expression
    assert 'c."m".config' in expression
    assert "ok = false" in expression


def test_conflicts_name_each_machine_once(
    metadata: dict[str, Any],
) -> None:
    _second_machine(metadata, validationHash=HASH)
    entries = {
        machine: gate.read_metadata_entry(raw)
        for machine, raw in metadata.items()
    }
    conflicts = gate.shared_generator_conflicts(
        {m: e for m, e in entries.items() if e is not None}
    )
    assert len(conflicts) == 1
    message, involved = conflicts[0]
    assert "shared-prompted" in message
    assert sorted(involved) == sorted([MACHINE, OTHER])
