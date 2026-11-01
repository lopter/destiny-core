# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the policy table and the selection of a key file.

The tests load each table from JSON, because pydantic is less strict for
JSON than for a dict, and a deployment always loads JSON.
"""

import json
from pathlib import Path
from typing import NamedTuple

import pytest
from clan_destiny.buildbot.common import refs

from clan_destiny.buildbot.signer import config

DATA = Path(__file__).parent / "data"


class Selected(NamedTuple):
    ref: str
    policy_name: str
    #: The key name, which is also the name of the key file.
    key_name: str


_SELECTED: dict[str, Selected] = {
    "shared": Selected(
        ref="refs/heads/wip",
        policy_name="admin",
        key_name="clan-admin-1",
    ),
    "owner-a": Selected(
        ref="refs/heads/owner-a/feature",
        policy_name="user-owner-a",
        key_name="clan-user-owner-a-1",
    ),
    "owner-b": Selected(
        ref="refs/heads/owner-b/wip",
        policy_name="user-owner-b",
        key_name="clan-user-owner-b-1",
    ),
}

_REFUSED: dict[str, str] = {
    "main": "refs/heads/main",
    "a-tag": "refs/tags/v1",
    # A longer name that starts with the shared name.
    "extends-the-shared-name": "refs/heads/wip-sneaky",
    # A prefix of an account that has no policy.
    "nobodys-prefix": "refs/heads/owner-c/feature",
}


@pytest.fixture
def keys_dir(tmp_path: Path) -> Path:
    """Return the directory of the key files."""
    directory = tmp_path / "secrets"
    directory.mkdir()
    return directory


@pytest.fixture
def table(keys_dir: Path) -> config.Config:
    """Return the table with three policies, and create its key files."""
    return _table_from(DATA / "signer-config.json", keys_dir)


@pytest.mark.parametrize(
    "ref, policy_name, key_name",
    tuple(_SELECTED.values()),
    ids=tuple(_SELECTED),
)
def test_a_reference_selects_one_row_and_its_key_file(
    table: config.Config,
    keys_dir: Path,
    ref: str,
    policy_name: str,
    key_name: str,
) -> None:
    """Check that each row gives its own key file."""
    selected = table.select(ref)
    assert selected.policy_name == policy_name
    assert selected.key_names == (key_name,)
    assert selected.secret_key_paths == (keys_dir / key_name,)


@pytest.mark.parametrize("ref", tuple(_REFUSED.values()), ids=tuple(_REFUSED))
def test_a_reference_no_row_covers_is_refused(
    table: config.Config, ref: str
) -> None:
    """Check that the error names the reference."""
    with pytest.raises(config.Error, match=ref):
        table.select(ref)


def test_a_table_whose_rows_overlap_does_not_load(keys_dir: Path) -> None:
    """Check that the error names the two policies."""
    with pytest.raises(ValueError) as caught:
        _table_from(DATA / "signer-config-overlapping.json", keys_dir)
    assert "admin" in str(caught.value)
    assert "user-owner-a" in str(caught.value)


def test_the_rule_that_defeated_the_anchor_check_is_unrepresentable() -> None:
    r"""Check that alternation and a trailing newline do not extend a rule.

    With a regular expression, `^refs/heads/(wip|x)|y$` matches
    `refs/heads/wip-sneaky`, and `$` matches before `\n`.
    """
    admin = refs.LiteralRef(kind="literal", ref="refs/heads/wip")
    assert admin.accepts("refs/heads/wip")
    assert not admin.accepts("refs/heads/wip-sneaky")
    assert not admin.accepts("refs/heads/wip\n")

    owner = refs.OwnerPrefix(kind="ownerPrefix", prefix="refs/heads/owner-a")
    assert owner.accepts("refs/heads/owner-a/topic")
    # The prefix itself and a longer name with the same start do not match.
    assert not owner.accepts("refs/heads/owner-a")
    assert not owner.accepts("refs/heads/owner-a/")
    assert not owner.accepts("refs/heads/owner-abc/topic")


def test_a_row_whose_key_is_unreadable_is_refused_by_name(
    keys_dir: Path,
) -> None:
    """Check that the other rows continue to sign."""
    revoked = "clan-user-owner-a-1"
    table = _table_from(
        DATA / "signer-config.json",
        keys_dir,
        missing=frozenset({revoked}),
    )
    disabled = table.check_keys()
    assert [row.key_names for row in disabled] == [(revoked,)]

    with pytest.raises(config.Error) as caught:
        table.select("refs/heads/owner-a/feature")
    assert "user-owner-a" in str(caught.value)
    assert str(keys_dir / revoked) in str(caught.value)

    for case in _SELECTED.values():
        if case.key_name == revoked:
            continue
        assert table.select(case.ref).key_names == (case.key_name,)


def _table_from(
    path: Path,
    keys_dir: Path,
    missing: frozenset[str] = frozenset(),
) -> config.Config:
    """Load the table of `path`, with its key files in `keys_dir`.

    The function does not create the key files in `missing`.
    """
    payload = json.loads(path.read_text())
    for row in payload["policies"]:
        row["secretKeyPaths"] = [
            str(keys_dir / name) for name in row["keyNames"]
        ]
        for name in row["keyNames"]:
            if name not in missing:
                (keys_dir / name).write_text("not a key\n")
    table = config.Config.model_validate_json(json.dumps(payload))
    table.check_keys()
    return table
