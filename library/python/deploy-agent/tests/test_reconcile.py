# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for `reconcile-signatures` on the build host: which paths get an
entry, how a refusal of the operation is read, and what the report says.
"""

import json
import subprocess
from typing import NamedTuple

import dobles  # type: ignore[import-untyped]
import pytest

from clan_destiny.deploy_agent import (
    config,
    protocol,
    reconcile,
    signatures,
)

from . import fixtures

DATA = fixtures.DATA

MACHINE = "wks-aaa-owned"
TOPLEVEL = f"/nix/store/{'1' * 32}-nixos-system-{MACHINE}-25.11"
UNIT = f"/nix/store/{'2' * 32}-unit-sshd.service"
UPSTREAM = f"/nix/store/{'3' * 32}-glibc-2.44"
CA_PATH = f"/nix/store/{'4' * 32}-source"
ADMIN_SIG = "clan-admin-1:" + "A" * 86 + "=="
UPSTREAM_SIG = "cache.nixos.org-1:" + "B" * 86 + "=="
LOCAL_SIG = "wks-aaa-owned-local-1:" + "C" * 86 + "=="
KEY_NAMES = frozenset({"cache.nixos.org-1", "clan-admin-1"})


def _info(
    path: str, *sigs: str, ca: bool = False
) -> signatures.PathInfo:
    return signatures.PathInfo(
        path=path,
        nar_hash="sha256-" + "A" * 43 + "=",
        nar_size=1,
        references=(),
        signatures=sigs,
        content_addressed=ca,
    )


class EntriesCase(NamedTuple):
    closure: dict[str, signatures.PathInfo]
    entries: dict[str, tuple[str, ...]]


_ENTRIES: dict[str, EntriesCase] = {
    "integrity-signatures-only": EntriesCase(
        closure={UNIT: _info(UNIT, ADMIN_SIG, LOCAL_SIG)},
        entries={UNIT: (ADMIN_SIG,)},
    ),
    "upstream-path": EntriesCase(
        closure={UPSTREAM: _info(UPSTREAM, UPSTREAM_SIG, ADMIN_SIG)},
        entries={UPSTREAM: (UPSTREAM_SIG, ADMIN_SIG)},
    ),
    "no-integrity-signature": EntriesCase(
        closure={UNIT: _info(UNIT, LOCAL_SIG)},
        entries={},
    ),
    "content-addressed-needs-none": EntriesCase(
        closure={CA_PATH: _info(CA_PATH, ADMIN_SIG, ca=True)},
        entries={},
    ),
}


@pytest.mark.parametrize(
    "closure, entries", tuple(_ENTRIES.values()), ids=tuple(_ENTRIES)
)
def test_request_entries(
    closure: dict[str, signatures.PathInfo],
    entries: dict[str, tuple[str, ...]],
) -> None:
    found = reconcile.request_entries(closure, key_names=KEY_NAMES)
    assert found == entries


def _agent_error(message: str) -> str:
    return protocol.SENTINEL + json.dumps({"error": message}) + "\n"


_REFUSED: dict[str, tuple[str, bool]] = {
    "key-may-not-ask": (
        _agent_error(
            "add-signatures is not an operation this key may ask for "
            "(allowed: ping, register-root)"
        ),
        True,
    ),
    "another-refusal": (
        _agent_error("Authorization failed: not a machine of this zone"),
        False,
    ),
    "marker-outside-the-error-line": (
        "add-signatures is not an operation this key may ask for\n"
        + _agent_error("copy-sigs failed"),
        False,
    ),
    "no-error-line": ("ssh: connect to host x port 22: refused\n", False),
}


@pytest.mark.parametrize(
    "stderr, expected", tuple(_REFUSED.values()), ids=tuple(_REFUSED)
)
def test_refused_operation(stderr: str, expected: bool) -> None:
    assert reconcile.refused_operation(stderr) is expected


@pytest.fixture
def cfg() -> config.Config:
    """Return the fixture policy, whose integrity set has the upstream key
    and `clan-admin-1`."""
    return config.Config.model_validate_json(
        (DATA / "config.json").read_text()
    )


def _closure(closure: dict[str, signatures.PathInfo]) -> None:
    dobles.expect(signatures).read_closure.with_args(TOPLEVEL).and_return(
        closure
    ).once()


def _reconcile(cfg: config.Config) -> protocol.ReconcileSignaturesReport:
    return reconcile.reconcile(
        cfg,
        machine=MACHINE,
        toplevel=TOPLEVEL,
        receiver="nsrv-aaa-receiver.example.invalid",
        identity="/run/credentials/worker-deploy",
        known_hosts="/etc/ssh/ssh_known_hosts",
        request_id=f"tests/nix-add-signatures-{MACHINE}",
    )


def _ssh_returns(returncode: int, stdout: str = "", stderr: str = "") -> None:
    def is_ssh(argv: list[str], **kwargs: object) -> bool:
        request = protocol.decode_request(str(kwargs["input"]).encode())
        return (
            argv[:3] == ["ssh", "-F", "none"]
            and argv[-1] == "root@nsrv-aaa-receiver.example.invalid"
            and isinstance(request, protocol.AddSignaturesRequest)
            and request.signatures == {UNIT: (ADMIN_SIG,)}
        )

    dobles.expect(subprocess).run.with_args_validator(is_ssh).and_return(
        subprocess.CompletedProcess(
            args=[], returncode=returncode, stdout=stdout, stderr=stderr
        )
    ).once()


def test_the_reply_of_the_agent_is_in_the_report(cfg: config.Config) -> None:
    _closure({UNIT: _info(UNIT, ADMIN_SIG)})
    refusal = protocol.Refusal(path=UNIT, key_name="clan-admin-1", reason="x")
    reply = protocol.AddSignaturesResult(
        machine=MACHINE, added=0, refused=(refusal,), unsigned=(UPSTREAM,)
    )
    _ssh_returns(0, stdout=reply.to_line() + "\n")

    report = _reconcile(cfg)

    assert report.entries == 1
    assert report.refused == (refusal,)
    assert report.unsigned == (UPSTREAM,)
    assert report.repair is None
    assert report.request_bytes > 0


def test_a_key_that_may_not_ask_asks_for_a_repair(
    cfg: config.Config,
) -> None:
    _closure({UNIT: _info(UNIT, ADMIN_SIG)})
    _ssh_returns(
        1,
        stderr=_agent_error(
            "add-signatures is not an operation this key may ask for "
            "(allowed: ping, register-root)"
        ),
    )

    report = _reconcile(cfg)

    assert report.repair == protocol.RepairReason.AGENT_REFUSED_OPERATION


def test_another_refusal_is_an_error(cfg: config.Config) -> None:
    _closure({UNIT: _info(UNIT, ADMIN_SIG)})
    _ssh_returns(1, stderr=_agent_error("Authorization failed: no"))

    with pytest.raises(reconcile.ReconcileError, match="status 1"):
        _reconcile(cfg)


def test_a_request_too_long_is_not_sent(cfg: config.Config) -> None:
    # One signature of 512 bytes, the longest the protocol takes, for
    # each of 9000 paths.
    long_sig = "clan-admin-1:" + "A" * 499
    paths = [f"/nix/store/{i:032d}-unit-{i}.service" for i in range(9000)]
    _closure({path: _info(path, long_sig) for path in paths})
    dobles.expect(subprocess).run.never()

    report = _reconcile(cfg)

    assert report.repair == protocol.RepairReason.REQUEST_TOO_LONG
    assert report.request_bytes > protocol.MAX_REQUEST_BYTES
