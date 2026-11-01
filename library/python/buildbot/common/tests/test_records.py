# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the record store: the writes, the errors, the mode, the pruning."""

import json
import os
import stat
from pathlib import Path

import pytest

from clan_destiny.buildbot.common import records

FIRST = "a" * 40
SECOND = "b" * 40
SHARED = "nsrv-aaa-shared"
OWNED = "wks-aaa-owned"
SOURCE = f"/nix/store/{'1' * 32}-source"

#: A fixed time, for the tests that set the mtime of a record.
_EPOCH = 1761100000

RECORDS_KEPT = 3

WIP = "refs/heads/wip"
OWNER = "refs/heads/someone/topic"


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    return tmp_path / "evaluations"


@pytest.fixture
def store(directory: Path) -> records.Store:
    return records.Store(directory, RECORDS_KEPT)


def test_a_machine_is_readable_before_the_run_ends(
    store: records.Store, directory: Path
) -> None:
    """A reader finds a machine before the other machines are written."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    reader = records.Store(directory)

    evaluation = reader.get(FIRST)
    assert evaluation is not None
    assert evaluation.toplevel_for(SHARED) == _top(SHARED)
    assert evaluation.toplevel_for(OWNED) is None


def test_a_later_machine_joins_the_same_commit(
    store: records.Store,
) -> None:
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=OWNED,
        toplevel=_top(OWNED),
    )

    evaluation = store.get(FIRST)
    assert evaluation is not None
    assert evaluation.toplevels == {
        SHARED: _top(SHARED),
        OWNED: _top(OWNED),
    }


def test_a_second_push_does_not_invalidate_the_first(
    store: records.Store,
) -> None:
    """The record of the first commit stays after a second commit."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    store.add(
        commit=SECOND,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=f"{_top(SHARED)}-two",
    )

    first = store.get(FIRST)
    second = store.get(SECOND)
    assert first is not None
    assert second is not None
    assert first.toplevel_for(SHARED) != second.toplevel_for(SHARED)


def test_an_unrecorded_commit_is_absent_and_not_an_error(
    store: records.Store,
) -> None:
    """`get` returns None for a commit with no record."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    assert store.get(SECOND) is None


def test_a_corrupt_record_is_not_an_absent_one(
    store: records.Store, directory: Path
) -> None:
    """`get` raises `records.Error` for a record that it cannot parse."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    for path in directory.iterdir():
        path.write_text("{")

    with pytest.raises(records.Error, match="not a record"):
        store.get(FIRST)


def test_a_corrupt_record_does_not_cost_the_machines_beside_it(
    store: records.Store, directory: Path
) -> None:
    """`add` raises, and does not replace a record that it cannot parse."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    (directory / f"{FIRST}.json").write_text("{")

    with pytest.raises(records.Error):
        store.add(
            commit=FIRST,
            ref=WIP,
            source_path=SOURCE,
            machine=OWNED,
            toplevel=_top(OWNED),
        )


def test_a_record_is_readable_by_the_signers_group(
    store: records.Store, directory: Path
) -> None:
    """A record has `RECORD_MODE`, and not the 0600 of `mkstemp`."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    mode = stat.S_IMODE((directory / f"{FIRST}.json").stat().st_mode)
    assert mode == records.RECORD_MODE


def test_pruning_keeps_the_newest(
    store: records.Store, directory: Path
) -> None:
    """The store keeps the newest `RECORDS_KEPT` commits of a reference."""
    commits = [chr(ord("a") + index) * 40 for index in range(5)]
    for commit in commits:
        store.add(
            commit=commit,
            ref=WIP,
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )

    kept = sorted(commit for commit in commits if store.get(commit) is not None)
    assert kept == sorted(commits[-RECORDS_KEPT:])


def test_pruning_does_not_read_the_clock(
    store: records.Store, directory: Path
) -> None:
    """The pruning order does not change when the mtimes go back."""
    commits = [chr(ord("a") + index) * 40 for index in range(4)]
    for index, commit in enumerate(commits):
        store.add(
            commit=commit,
            ref=WIP,
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )
        # Make each record older than the record before it.
        _set_mtime(directory / f"{commit}.json", _EPOCH - 1000 * index)

    kept = {commit for commit in commits if store.get(commit) is not None}
    assert kept == set(commits[-RECORDS_KEPT:])


def test_a_burst_on_one_branch_keeps_another_branchs_record(
    store: records.Store,
) -> None:
    """Many commits on one reference do not delete the record of another."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    for index in range(RECORDS_KEPT * 2):
        store.add(
            commit=f"{index:040x}",
            ref=OWNER,
            source_path=SOURCE,
            machine=OWNED,
            toplevel=_top(OWNED),
        )

    assert store.get(FIRST) is not None
    assert store.get(f"{0:040x}") is None
    assert store.get(f"{RECORDS_KEPT * 2 - 1:040x}") is not None


def test_a_commit_reached_by_two_branches_is_kept_by_either(
    store: records.Store,
) -> None:
    """The store keeps a record while one of its references keeps it."""
    for ref in (WIP, OWNER):
        store.add(
            commit=FIRST,
            ref=ref,
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )
    for index in range(RECORDS_KEPT):
        store.add(
            commit=f"{index + 1:040x}",
            ref=OWNER,
            source_path=SOURCE,
            machine=OWNED,
            toplevel=_top(OWNED),
        )

    evaluation = store.get(FIRST)
    assert evaluation is not None
    assert set(evaluation.refs) == {WIP, OWNER}


def test_a_commit_evaluated_again_becomes_the_newest(
    store: records.Store,
) -> None:
    """A commit that is evaluated again becomes the newest of its reference."""
    old = "0" * 40
    store.add(
        commit=old,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    later = [f"{index + 1:040x}" for index in range(RECORDS_KEPT - 1)]
    for commit in later:
        store.add(
            commit=commit,
            ref=WIP,
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )
    # Evaluate again, with two machines in one run.
    for machine in (SHARED, OWNED):
        store.add(
            commit=old,
            ref=WIP,
            source_path=SOURCE,
            machine=machine,
            toplevel=_top(machine),
        )
    store.add(
        commit="f" * 40,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )

    assert store.get(old) is not None
    assert store.get(later[0]) is None


def test_a_deleted_branch_keeps_nothing(store: records.Store) -> None:
    """`forget_refs` deletes a record that only a deleted branch keeps."""
    for ref, commit in ((OWNER, FIRST), (OWNER, SECOND), (WIP, SECOND)):
        store.add(
            commit=commit,
            ref=ref,
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )

    store.forget_refs({WIP})

    assert store.get(FIRST) is None
    second = store.get(SECOND)
    assert second is not None
    assert set(second.refs) == {WIP}


def test_the_store_is_capped_whatever_the_branches(directory: Path) -> None:
    store = records.Store(directory, records_kept=3, records_max=4)
    for index in range(6):
        store.add(
            commit=f"{index:040x}",
            ref=f"refs/heads/owner-{index}/topic",
            source_path=SOURCE,
            machine=SHARED,
            toplevel=_top(SHARED),
        )

    kept = store.commits()
    assert kept == {f"{index:040x}" for index in range(2, 6)}


def _top(machine: str) -> str:
    return f"/nix/store/{'0' * 32}-nixos-system-{machine}-25.11"


def _set_mtime(path: Path, when: int) -> None:
    os.utime(path, (when, when))


def test_a_record_with_a_field_this_reader_does_not_know_is_read(
    store: records.Store, directory: Path
) -> None:
    """The store reads a record that has an unknown field."""
    store.add(
        commit=FIRST,
        ref=WIP,
        source_path=SOURCE,
        machine=SHARED,
        toplevel=_top(SHARED),
    )
    path = directory / f"{FIRST}.json"
    payload = json.loads(path.read_text())
    payload["later"] = {"anything": 1}
    path.write_text(json.dumps(payload))

    evaluation = store.get(FIRST)
    assert evaluation is not None
    assert evaluation.toplevel_for(SHARED) == _top(SHARED)
