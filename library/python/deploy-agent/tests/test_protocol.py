# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the decoding of replies and requests with unknown or missing
fields.
"""

import json

import pytest

from clan_destiny.deploy_agent import protocol

TOPLEVEL = f"/nix/store/{'0' * 32}-nixos-system-nsrv-aaa-shared-25.11"


def _reply(payload: dict[str, object]) -> str:
    return protocol.SENTINEL + json.dumps(payload)


def test_a_reply_field_this_reader_does_not_know_is_ignored() -> None:
    result = protocol.find_result(
        _reply(
            {
                "op": "deploy",
                "machine": "nsrv-aaa-shared",
                "generation": 42,
                "label": "25.11",
                "action": "switch",
                "signer": "clan-admin-1",
                "signer_policy": "admin",
                "reported_by_a_later_release": True,
            }
        )
    )
    assert isinstance(result, protocol.DeployResult)
    assert result.generation == 42


def test_a_ping_from_an_agent_that_reports_no_keys_is_read() -> None:
    """A ping reply without the key names decodes, with None for them."""
    result = protocol.find_result(
        _reply({"op": "ping", "machine": "nsrv-aaa-shared"})
    )
    assert isinstance(result, protocol.PingResult)
    assert result.accepted_keys is None
    assert result.zone_accepted_keys is None


def test_a_reply_missing_a_field_its_operation_produces_is_refused() -> None:
    with pytest.raises(protocol.DecodeError):
        protocol.find_result(
            _reply(
                {
                    "op": "register-root",
                    "machine": "nsrv-aaa-shared",
                    "signer": "clan-admin-1",
                    "signer_policy": "admin",
                }
            )
        )


def test_a_request_field_the_agent_does_not_know_is_refused() -> None:
    line = json.dumps(
        {
            "v": 1,
            "op": "deploy",
            "toplevel": TOPLEVEL,
            "action": "switch",
            "request_id": "tests/deploy",
            "signer": "clan-admin-1",
        }
    ).encode()
    with pytest.raises(protocol.DecodeError):
        protocol.decode_request(line)
