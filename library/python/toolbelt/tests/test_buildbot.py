# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `buildbot repair-signatures`: which paths it repairs, and
when it fails."""

import json
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
from click.testing import CliRunner
from dobles import expect  # type: ignore[import-untyped]

import toolbelt

RECEIVER = "nsrv-aaa-receiver.example.invalid"
TOPLEVEL = f"/nix/store/{'1' * 32}-nixos-system-wks-aaa-owned-25.11"
UNIT = f"/nix/store/{'2' * 32}-unit-sshd.service"
SOURCE = f"/nix/store/{'3' * 32}-source"
#: One entry of `nix path-info --json`.
type PathInfo = dict[str, object]

SIGNED: PathInfo = {"ca": None, "signatures": ["clan-admin-1:AAAA"]}
#: Signed by a key outside the integrity set, for example a purged key.
OTHER_KEY: PathInfo = {"ca": None, "signatures": ["clan-admin-0:AAAA"]}
UNSIGNED: PathInfo = {"ca": None, "signatures": []}
CONTENT_ADDRESSED: PathInfo = {"ca": "fixed:r:sha256:abc", "signatures": []}


@pytest.fixture
def policy(tmp_path: Path) -> Path:
    """Write a deploy agent policy with two integrity keys."""
    path = tmp_path / "deploy-agent.json"
    path.write_text(
        json.dumps(
            {
                "integrityKeys": [
                    "cache.nixos.org-1:Y2FjaGU=",
                    "clan-admin-1:YWRtaW4=",
                ]
            }
        )
    )
    return path


class RepairCase(NamedTuple):
    #: The copy of `UNIT` on the receiver, at each read.
    reads: tuple[PathInfo, ...]
    copies: bool
    exit_code: int


_CASES: dict[str, RepairCase] = {
    "nothing-to-repair": RepairCase(
        reads=(SIGNED,), copies=False, exit_code=0
    ),
    "repaired": RepairCase(
        reads=(UNSIGNED, SIGNED), copies=True, exit_code=0
    ),
    "key-outside-the-integrity-set": RepairCase(
        reads=(OTHER_KEY, SIGNED), copies=True, exit_code=0
    ),
    "copy-that-differs": RepairCase(
        reads=(UNSIGNED, UNSIGNED), copies=True, exit_code=1
    ),
}


@pytest.mark.parametrize(
    "reads, copies, exit_code", tuple(_CASES.values()), ids=tuple(_CASES)
)
def test_repair_signatures(
    policy: Path,
    caplog: pytest.LogCaptureFixture,
    reads: tuple[PathInfo, ...],
    copies: bool,
    exit_code: int,
) -> None:
    outputs = iter(reads)
    copied = []

    def run(argv: list[str], **kwargs: object) -> object:
        if argv[:4] == ["ssh", f"root@{RECEIVER}", "nix", "path-info"]:
            assert argv[-1] == TOPLEVEL
            payload = {
                TOPLEVEL: SIGNED,
                UNIT: next(outputs),
                SOURCE: CONTENT_ADDRESSED,
            }
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps(payload), stderr=""
            )
        # Only the unsigned path, and not the content-addressed one.
        assert argv[:3] == ["nix", "store", "copy-sigs"]
        assert f"ssh-ng://root@{RECEIVER}?max-connections=16" in argv
        assert kwargs["input"] == f"{UNIT}\n"
        copied.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    # One `nix path-info` per read, and one `nix store copy-sigs` if copies.
    times = len(reads) + int(copies)
    run_expectation = expect(subprocess).run.and_return_result_of(run)
    run_expectation.exactly(times).times  # noqa: B018

    result = CliRunner().invoke(
        toolbelt.main,
        [
            "buildbot",
            "repair-signatures",
            "--receiver",
            RECEIVER,
            "--toplevel",
            TOPLEVEL,
            "--policy",
            str(policy),
        ],
    )

    assert result.exit_code == exit_code, result.output
    assert bool(copied) is copies
    assert next(outputs, None) is None
    if exit_code != 0:
        assert "nix copy --to 'file://" in caplog.text
        assert "clan-destiny-repair?compression=zstd' " in caplog.text
        assert (
            f'ssh root@{RECEIVER} "nix store repair --option substituters '
            "file:///root/clan-destiny-repair --option max-jobs 0 --option "
            f"builders '' {UNIT}\"" in caplog.text
        )


def test_a_policy_without_integrity_keys_is_refused(tmp_path: Path) -> None:
    policy = tmp_path / "deploy-agent.json"
    policy.write_text(json.dumps({"machine": "wks-aaa-owned"}))
    expect(subprocess).run.never()

    result = CliRunner().invoke(
        toolbelt.main,
        [
            "buildbot",
            "repair-signatures",
            "--receiver",
            RECEIVER,
            "--toplevel",
            TOPLEVEL,
            "--policy",
            str(policy),
        ],
    )

    assert result.exit_code == 1
    assert "has no integrityKeys" in result.output
