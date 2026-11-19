# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for each provenance check, and for the arguments of
`nix store verify`. The double of `nix path-info` and the double of
`nix store verify` can give different answers.
"""

import contextlib
import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import pydantic
import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.deploy_agent import config, provenance

DATA = Path(__file__).parent / "data"

MACHINE = "nsrv-aaa-shared"
#: A machine with an owner, in the zone of `MACHINE`. This host pins its
#: roots, but does not activate its closures.
OTHER_MACHINE = "wks-aaa-owned"
#: The owner key of `OTHER_MACHINE`. It is not an accepted key of the
#: host.
OWNER_KEY = "clan-user-aaa-1"
#: A policy that covers no machine of this zone.
FOREIGN_KEY = "clan-user-bbb-1"
ADMIN_KEY = "clan-admin-1"
HASH = "0" * 32

#: A function that returns the exit status of `nix store verify` for an
#: argv.
type Verifier = Callable[[Sequence[str]], int]

type ExpectedOutcome = (
    pytest.RaisesExc[BaseException] | contextlib.nullcontext[None]
)


class NixCommands(NamedTuple):
    """The number of `nix` commands of each kind that a check runs."""

    #: `nix path-info`.
    path_infos: int
    #: `nix store verify` of the toplevel, one for each accepted key.
    key_checks: int
    #: `nix store verify --recursive` with the integrity keys.
    closure_checks: int


@dataclass(frozen=True)
class Case:
    config_file: str
    path_info_file: str
    #: The machine name in the store path.
    path_machine: str
    #: The contents of `<toplevel>/etc/hostname`, or None for no file.
    hostname: str | None
    verify: Verifier
    commands: NixCommands
    expected: ExpectedOutcome
    expected_signers: frozenset[str]


def _accepts(*keys: str, closure: tuple[str, ...] | None = None) -> Verifier:
    """Return a verifier that accepts only `keys` for the per-key check.

    Args:
        keys: The keys that pass the per-key check.
        closure: The keys that pass the recursive check. If None, the
            recursive check always passes.
    """

    def verify(argv: Sequence[str]) -> int:
        trusted = _option(argv, "trusted-public-keys") or ""
        if "--recursive" in argv:
            if closure is None:
                return 0
            return 0 if any(key in trusted for key in closure) else 2
        return 0 if any(key in trusted for key in keys) else 2

    return verify


def _integrity_fails(argv: Sequence[str]) -> int:
    if "--recursive" in argv:
        return 1
    return 0


def _nothing_verifies(argv: Sequence[str]) -> int:
    return 0 if "--recursive" in argv else 2


_CASES: dict[str, Case] = {
    "good-closure": Case(
        config_file="config.json",
        path_info_file="path-info-input-addressed.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_accepts(ADMIN_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=1,
            closure_checks=1,
        ),
        expected=contextlib.nullcontext(),
        expected_signers=frozenset({ADMIN_KEY}),
    ),
    # The error must name the accepted keys.
    "no-verifying-signature": Case(
        config_file="config.json",
        path_info_file="path-info-unsigned.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_nothing_verifies,
        commands=NixCommands(
            path_infos=2,
            key_checks=1,
            closure_checks=0,
        ),
        expected=pytest.raises(
            provenance.VerificationError, match="clan-admin-1"
        ),
        expected_signers=frozenset(),
    ),
    # The signature has the name `clan-admin-1`, but it is not valid.
    "forged-signature-name": Case(
        config_file="config.json",
        path_info_file="path-info-input-addressed.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_nothing_verifies,
        commands=NixCommands(
            path_infos=2,
            key_checks=1,
            closure_checks=0,
        ),
        expected=pytest.raises(
            provenance.VerificationError,
            match="no signature that verifies",
        ),
        expected_signers=frozenset(),
    ),
    "content-addressed": Case(
        config_file="config.json",
        path_info_file="path-info-content-addressed.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_accepts(ADMIN_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=0,
            closure_checks=0,
        ),
        expected=pytest.raises(
            provenance.VerificationError, match="content addressed"
        ),
        expected_signers=frozenset(),
    ),
    "name-is-another-machine": Case(
        config_file="config.json",
        path_info_file="path-info-input-addressed.json",
        path_machine=OTHER_MACHINE,
        hostname=OTHER_MACHINE,
        verify=_accepts(ADMIN_KEY),
        commands=NixCommands(
            path_infos=0,
            key_checks=0,
            closure_checks=0,
        ),
        expected=pytest.raises(
            provenance.VerificationError, match="is not a system closure"
        ),
        expected_signers=frozenset(),
    ),
    # The path name is correct, but `etc/hostname` is not. A
    # configuration can change `system.name`, thus the agent checks both.
    "hostname-file-disagrees": Case(
        config_file="config.json",
        path_info_file="path-info-input-addressed.json",
        path_machine=MACHINE,
        hostname=OTHER_MACHINE,
        verify=_accepts(ADMIN_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=1,
            closure_checks=0,
        ),
        expected=pytest.raises(
            provenance.VerificationError, match="declares hostname"
        ),
        expected_signers=frozenset(),
    ),
    "closure-integrity-fails": Case(
        config_file="config.json",
        path_info_file="path-info-input-addressed.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_integrity_fails,
        commands=NixCommands(
            path_infos=1,
            key_checks=1,
            closure_checks=1,
        ),
        expected=pytest.raises(
            provenance.VerificationError, match="do not verify"
        ),
        expected_signers=frozenset(),
    ),
    # During a key rotation, the old key and the new key both sign.
    "two-keys-of-one-policy": Case(
        config_file="config-rotation.json",
        path_info_file="path-info-rotation.json",
        path_machine=MACHINE,
        hostname=MACHINE,
        verify=_accepts("clan-admin-1", "clan-admin-2"),
        commands=NixCommands(
            path_infos=1,
            key_checks=2,
            closure_checks=1,
        ),
        expected=contextlib.nullcontext(),
        expected_signers=frozenset({"clan-admin-1", "clan-admin-2"}),
    ),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    result: Case = request.param
    return result


@pytest.fixture
def cfg(case: Case) -> config.Config:
    return config.Config.from_path(DATA / case.config_file)


@pytest.fixture
def toplevel(case: Case, tmp_path: Path) -> str:
    """Return a directory with the name of a system closure.

    The hostname check reads a file in it.
    """
    path = tmp_path / f"{HASH}-nixos-system-{case.path_machine}-25.11"
    (path / "etc").mkdir(parents=True)
    if case.hostname is not None:
        (path / "etc" / "hostname").write_text(f"{case.hostname}\n")
    return str(path)


@pytest.fixture
def calls(case: Case, toplevel: str) -> list[list[str]]:
    return _double_nix(
        toplevel, case.path_info_file, case.verify, commands=case.commands
    )


def _double_nix(
    toplevel: str,
    path_info_file: str,
    verify: Verifier,
    *,
    commands: NixCommands,
) -> list[list[str]]:
    """Replace `subprocess.run` for `nix path-info` and `nix store verify`.

    Args:
        commands: The number of commands of each kind that the test runs.

    Returns:
        The list of each argv, which fills as the commands run.
    """
    recorded: list[list[str]] = []
    payload = json.loads((DATA / path_info_file).read_text())
    path_info = {toplevel: payload["__PATH__"]}

    def run(
        argv: Sequence[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        recorded.append(list(argv))
        if "path-info" in argv:
            return subprocess.CompletedProcess(
                args=list(argv),
                returncode=0,
                stdout=json.dumps(path_info),
                stderr="",
            )
        returncode = verify(argv)
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=returncode,
            stdout="",
            stderr="" if returncode == 0 else "path is untrusted",
        )

    for is_kind, times in (
        (_is_path_info, commands.path_infos),
        (_is_key_check, commands.key_checks),
        (_is_closure_check, commands.closure_checks),
    ):
        expect(subprocess).run.with_args_validator(
            is_kind
        ).and_return_result_of(run).exactly(times)
    return recorded


def _is_path_info(argv: Sequence[str], **kwargs: object) -> bool:
    return "path-info" in argv


def _is_key_check(argv: Sequence[str], **kwargs: object) -> bool:
    return "verify" in argv and "--recursive" not in argv


def _is_closure_check(argv: Sequence[str], **kwargs: object) -> bool:
    return "verify" in argv and "--recursive" in argv


@pytest.fixture
def receiver_cfg() -> config.Config:
    """Return the policy of the receiver, for the tests without a case."""
    return config.Config.from_path(DATA / "config.json")


@pytest.fixture
def zone_toplevel(tmp_path: Path) -> str:
    """Return a closure for `OTHER_MACHINE`."""
    path = tmp_path / f"{HASH}-nixos-system-{OTHER_MACHINE}-25.11"
    (path / "etc").mkdir(parents=True)
    (path / "etc" / "hostname").write_text(f"{OTHER_MACHINE}\n")
    return str(path)


def test_verify(
    case: Case,
    cfg: config.Config,
    toplevel: str,
    calls: list[list[str]],
) -> None:
    with case.expected:
        assert provenance.verify(cfg, toplevel) == case.expected_signers

    for argv in calls:
        if "verify" not in argv:
            continue
        # Without the option, nix also trusts each readable secret key.
        # The `is not None` check finds a missing option.
        assert _option(argv, "secret-key-files") is not None
        assert _option(argv, "secret-key-files") == ""
        assert _option(argv, "sigs-needed") == "1"
        assert "--quiet" in argv
        # A narinfo that the cache served before a signature was added
        # must not count.
        assert _option(argv, "narinfo-cache-positive-ttl") == "0"
        assert _option(argv, "narinfo-cache-negative-ttl") == "0"


@pytest.fixture
def good_calls(receiver_cfg: config.Config, tmp_path: Path) -> list[list[str]]:
    """Run a verification that passes all the checks, and return each argv.

    Most cases stop before the recursive check, thus these tests use
    this fixture.
    """
    path = tmp_path / f"{HASH}-nixos-system-{MACHINE}-25.11"
    (path / "etc").mkdir(parents=True)
    (path / "etc" / "hostname").write_text(f"{MACHINE}\n")
    toplevel = str(path)
    recorded = _double_nix(
        toplevel,
        "path-info-input-addressed.json",
        _accepts(ADMIN_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=1,
            closure_checks=1,
        ),
    )
    assert provenance.verify(receiver_cfg, toplevel) == frozenset({ADMIN_KEY})
    return recorded


def test_the_policy_decision_never_sees_an_integrity_key(
    receiver_cfg: config.Config, good_calls: list[list[str]]
) -> None:
    """No per-key check gets a key that is only an integrity key.

    The accepted keys are a subset of the integrity keys. Thus, only
    this test fails if the code merges the two sets.
    """
    integrity_only = {
        key.split(":", 1)[0] for key in receiver_cfg.integrity_keys
    } - set(config.key_names(receiver_cfg.accepted_keys))
    assert integrity_only, (
        "the fixture has to hold a key that integrity accepts and no "
        "policy does, or this test cannot fail"
    )

    policy_calls = [
        argv
        for argv in good_calls
        if "verify" in argv and "--recursive" not in argv
    ]
    assert policy_calls, "no per-key check ran"

    for argv in policy_calls:
        trusted = _option(argv, "trusted-public-keys")
        assert trusted is not None
        named = {entry.split(":", 1)[0] for entry in trusted.split()}
        # One key for each run, thus the check knows which policy signed.
        assert len(named) == 1
        assert not named & integrity_only


def test_the_closure_check_sees_both_sets(
    receiver_cfg: config.Config, good_calls: list[list[str]]
) -> None:
    """The recursive check gets the accepted keys and the integrity keys."""
    recursive = [
        argv
        for argv in good_calls
        if "verify" in argv and "--recursive" in argv
    ]
    assert recursive, "no closure check ran"

    for argv in recursive:
        trusted = _option(argv, "trusted-public-keys")
        assert trusted is not None
        named = {entry.split(":", 1)[0] for entry in trusted.split()}
        assert set(config.key_names(receiver_cfg.accepted_keys)) <= named
        assert {
            key.split(":", 1)[0] for key in receiver_cfg.integrity_keys
        } <= named


def test_substituters_are_passed_per_cache(
    cfg: config.Config, toplevel: str, calls: list[list[str]]
) -> None:
    """Only the recursive check gets one `--substituter` for each cache.

    `nix store verify` ignores substituters from other settings.
    """
    with contextlib.suppress(provenance.VerificationError):
        provenance.verify(cfg, toplevel)

    recursive = [argv for argv in calls if "--recursive" in argv]
    per_key = [
        argv for argv in calls if "verify" in argv and "--recursive" not in argv
    ]
    for argv in recursive:
        assert _substituters(argv) == list(cfg.substituters)
    for argv in per_key:
        assert _substituters(argv) == []


def test_verify_for_machine_refuses_outside_the_zone(
    cfg: config.Config, toplevel: str
) -> None:
    """A machine that is not in the zone fails before any command runs."""
    expect(subprocess).run.never()
    with pytest.raises(provenance.VerificationError, match="zone"):
        provenance.verify_for_machine(cfg, "nsrv-bbb-owned", toplevel)


def test_verify_for_machine_accepts_that_machines_own_policy(
    receiver_cfg: config.Config, zone_toplevel: str
) -> None:
    """The signature of the owner passes for the machine of the owner.

    `OWNER_KEY` is not an accepted key of the host. Thus, the keys of
    the host refuse this closure.
    """
    _double_nix(
        zone_toplevel,
        "path-info-user-signed.json",
        _accepts(OWNER_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=2,
            closure_checks=1,
        ),
    )
    signers = provenance.verify_for_machine(
        receiver_cfg, OTHER_MACHINE, zone_toplevel
    )
    assert signers == frozenset({OWNER_KEY})


def test_verify_for_machine_refuses_a_policy_no_zone_machine_names(
    receiver_cfg: config.Config, zone_toplevel: str
) -> None:
    """A key of a policy that no zone machine accepts fails.

    The machine is in the zone, but only the keys of that machine apply.
    """
    _double_nix(
        zone_toplevel,
        "path-info-user-signed.json",
        _accepts(FOREIGN_KEY),
        commands=NixCommands(
            path_infos=2,
            key_checks=2,
            closure_checks=0,
        ),
    )
    with pytest.raises(
        provenance.VerificationError, match="no signature that verifies"
    ):
        provenance.verify_for_machine(
            receiver_cfg, OTHER_MACHINE, zone_toplevel
        )


def test_a_path_another_policy_copied_first_passes_the_closure_check(
    receiver_cfg: config.Config, good_calls: list[list[str]], tmp_path: Path
) -> None:
    """A dependency with only the signature of the owner passes.

    `nix copy` skips a path that the receiver has, thus a shared path
    keeps the signature of the first policy that copied it.
    """
    path = tmp_path / "shared" / f"{HASH}-nixos-system-{MACHINE}-25.11"
    (path / "etc").mkdir(parents=True)
    (path / "etc" / "hostname").write_text(f"{MACHINE}\n")
    _double_nix(
        str(path),
        "path-info-input-addressed.json",
        _accepts(ADMIN_KEY, closure=(OWNER_KEY,)),
        commands=NixCommands(
            path_infos=1,
            key_checks=1,
            closure_checks=1,
        ),
    )

    assert provenance.verify(receiver_cfg, str(path)) == frozenset({ADMIN_KEY})


def test_the_closure_check_reads_one_set_for_every_machine(
    receiver_cfg: config.Config, zone_toplevel: str
) -> None:
    """A root for a zone machine uses the same integrity keys."""
    calls = _double_nix(
        zone_toplevel,
        "path-info-user-signed.json",
        _accepts(OWNER_KEY),
        commands=NixCommands(
            path_infos=1,
            key_checks=2,
            closure_checks=1,
        ),
    )
    provenance.verify_for_machine(receiver_cfg, OTHER_MACHINE, zone_toplevel)

    recursive = [argv for argv in calls if "--recursive" in argv]
    assert recursive, "no closure check ran"
    for argv in recursive:
        assert _option(argv, "trusted-public-keys") == " ".join(
            receiver_cfg.integrity_keys
        )


def test_a_policy_key_missing_from_the_integrity_set_is_refused() -> None:
    """The policy file is not valid if an accepted key is not an
    integrity key.
    """
    payload = json.loads((DATA / "config.json").read_text())
    payload["integrityKeys"] = [
        key
        for key in payload["integrityKeys"]
        if not key.startswith(f"{OWNER_KEY}:")
    ]
    with pytest.raises(pydantic.ValidationError, match=OWNER_KEY):
        config.Config.model_validate_json(json.dumps(payload))


def test_the_policy_file_refuses_verify_contents() -> None:
    """`verifyContents` is not a field, thus the policy file is not valid."""
    payload = json.loads((DATA / "config.json").read_text())
    payload["verifyContents"] = False
    with pytest.raises(pydantic.ValidationError, match="verifyContents"):
        config.Config.model_validate_json(json.dumps(payload))


def test_only_the_closure_check_skips_the_contents(
    good_calls: list[list[str]],
) -> None:
    """The per-key check hashes the toplevel, and the closure check does
    not hash the closure.
    """
    verify_calls = [argv for argv in good_calls if "verify" in argv]
    assert verify_calls, "no check ran"
    for argv in verify_calls:
        assert ("--no-contents" in argv) == ("--recursive" in argv)


def _option(argv: Sequence[str], name: str) -> str | None:
    """Return the value of `--option <name>` or of `--<name>`.

    Returns:
        The value, or None if the option is not there. Do not return
        `""` for a missing option, because an empty `secret-key-files`
        and a missing one have opposite effects.
    """
    for index, item in enumerate(argv):
        if item == name and index and argv[index - 1] == "--option":
            return argv[index + 1]
        if item == f"--{name}":
            return argv[index + 1]
    return None


def _substituters(argv: Sequence[str]) -> list[str]:
    return [
        argv[index + 1]
        for index, item in enumerate(argv)
        if item == "--substituter"
    ]
