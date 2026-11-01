# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests of the models of the nix-eval-jobs records.

The fixture is a file of JSON lines, thus the tests read the wire form.
"""

import json
from pathlib import Path

import pytest
from clan_destiny.buildbot.common.protocol.evaluator import CacheStatus

from clan_destiny.buildbot.evaluator import models

#: The data directory of this package.
DATA = Path(__file__).parent / "data"


def _records() -> list[dict[str, object]]:
    lines = (DATA / "eval-jobs.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _by_attr(attr: str) -> dict[str, object]:
    for record in _records():
        if record.get("attr") == attr:
            return record
    raise AssertionError(f"no record for {attr!r} in the fixture")


@pytest.mark.parametrize(
    ("attr", "kind"),
    [
        ("nsrv-aaa-shared", models.JobSuccess),
        ("wks-aaa-owned", models.JobSuccess),
        ("nsrv-bbb-owned", models.JobSuccess),
        ("broken", models.JobError),
        ("aggregate", models.JobError),
    ],
    ids=["not-built", "local", "cached", "error", "aggregate"],
)
def test_parse_record_classifies(
    attr: str, kind: type[models.JobSuccess | models.JobError]
) -> None:
    """Check that a record with `error` and `drvPath` is a `JobError`."""
    assert isinstance(models.parse_record(_by_attr(attr)), kind)


@pytest.mark.parametrize(
    ("attr", "status"),
    [
        ("nsrv-aaa-shared", CacheStatus.NOT_BUILT),
        ("wks-aaa-owned", CacheStatus.LOCAL),
        ("nsrv-bbb-owned", CacheStatus.CACHED),
    ],
    ids=["not-built", "local", "cached"],
)
def test_cache_status_is_passed_through(attr: str, status: CacheStatus) -> None:
    record = models.parse_record(_by_attr(attr))
    assert isinstance(record, models.JobSuccess)
    assert record.cache_status is status


def test_the_fatal_record_is_modelled() -> None:
    fatal = [
        record
        for record in _records()
        if isinstance(parsed := models.parse_record(record), models.JobError)
        and parsed.fatal
    ]
    assert len(fatal) == 1


def test_an_aggregate_error_keeps_its_derivation_path() -> None:
    record = models.parse_record(_by_attr("aggregate"))
    assert isinstance(record, models.JobError)
    assert record.drv_path is not None


def test_a_job_is_named_after_its_machine() -> None:
    """Check that the machine name comes from the attribute name."""
    record = models.parse_record(_by_attr("nsrv-aaa-shared"))
    assert isinstance(record, models.JobSuccess)
    job = models.Job.from_record("a" * 40, record)
    assert job.machine == "nsrv-aaa-shared"
    assert job.out_path == record.outputs["out"]


def test_unknown_fields_are_kept() -> None:
    """Check that `isCached` stays as an extra field, and is not read."""
    record = models.parse_record(_by_attr("nsrv-aaa-shared"))
    assert isinstance(record, models.JobSuccess)
    assert record.cache_status is CacheStatus.NOT_BUILT
    assert "isCached" in (record.model_extra or {})
