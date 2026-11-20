# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Pure unit tests for zfs.py — the security-critical ZFS surface (spec AR-2§7.1,
AR-2§7.1.1). Table-driven; no I/O except where a fixture stubs `subprocess.run`.

The `_build_argv` methods are the analogue of rsync.validate_server_command and
get the same adversarial treatment: the direction gate, append-only recv /
restore-pull refusal, dataset pinning/containment (incl. the trailing-newline
case a `$`-anchored re.match would admit), and flag closure. Plus decode
(extra='forbid'), the resume-token server-side pin, and the count-based,
forge-resistant GFS selection.
"""

import base64
import datetime
import json
import subprocess

import pydantic
import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.backups import config, zfs
from clan_destiny.backups.config import BackupAction, BackupDirection

DUMP, RESTORE = BackupAction.DUMP, BackupAction.RESTORE
PUSH, PULL = BackupDirection.PUSH, BackupDirection.PULL
PINNED = "tank/backup"


def _ctx(server_is_sender: bool) -> zfs.ServeContext:
    return zfs.ServeContext(
        pinned_dataset=PINNED,
        server_is_sender=server_is_sender,
        sync_snap_prefix="clan-destiny-backups:",
        retention_policy=None,
    )


# --------------------------------------------------------------------------- #
# AR-2§7.1 — the direction gate (the exfil/flip boundary)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("action", "direction"),
    [(DUMP, PUSH), (DUMP, PULL), (RESTORE, PUSH), (RESTORE, PULL)],
    ids=["dump-push", "dump-pull", "restore-push", "restore-pull"],
)
def test_send_build_argv_direction_gate(
    action: BackupAction, direction: BackupDirection
) -> None:
    from clan_destiny.backups import rsync

    server_sends = rsync.server_has_sender(action, direction)
    req = zfs.ZfsSendRequest(job_name="j", action=action.value, target="snap")
    if server_sends:
        argv = req._build_argv(_ctx(server_sends))
        assert argv[-1] == f"{PINNED}@snap"
    else:
        with pytest.raises(zfs.ZfsValidationError):
            req._build_argv(_ctx(server_sends))


@pytest.mark.parametrize(
    ("action", "direction"),
    [(DUMP, PUSH), (DUMP, PULL), (RESTORE, PUSH), (RESTORE, PULL)],
    ids=["dump-push", "dump-pull", "restore-push", "restore-pull"],
)
def test_recv_build_argv_direction_and_dump_only(
    action: BackupAction, direction: BackupDirection
) -> None:
    from clan_destiny.backups import rsync

    server_sends = rsync.server_has_sender(action, direction)
    req = zfs.ZfsRecvRequest(job_name="j", action=action.value)
    # recv is accepted iff the server is the receiver AND the action is dump
    # (restore-pull is unsupported, AR-2§2.5.3).
    if not server_sends and action is DUMP:
        argv = req._build_argv(_ctx(server_sends))
        assert argv[:2] == ["zfs", "receive"]
        assert "-F" not in argv  # append-only, always
    else:
        with pytest.raises(zfs.ZfsValidationError):
            req._build_argv(_ctx(server_sends))


def test_recv_restore_pull_refused_message() -> None:
    # The C1/H2 boundary: a server receive on a restore is refused server-side.
    req = zfs.ZfsRecvRequest(job_name="j", action="restore")
    with pytest.raises(
        zfs.ZfsValidationError, match="only permitted for dump"
    ):
        req._build_argv(_ctx(server_is_sender=False))


# --------------------------------------------------------------------------- #
# AR-2§7.1 — flag closure
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "base", "expected"),
    [
        (False, None, ["zfs", "send", "-c", "-L", "tank/backup@snap"]),
        (True, None, ["zfs", "send", "-c", "-L", "-w", "tank/backup@snap"]),
        (
            False,
            "old",
            ["zfs", "send", "-c", "-L", "-i", "@old", "tank/backup@snap"],
        ),
        (
            True,
            "old",
            ["zfs", "send", "-c", "-L", "-w", "-i", "@old", "tank/backup@snap"],
        ),
    ],
    ids=["full", "raw", "incremental", "raw-incremental"],
)
def test_send_flag_closure(
    raw: bool, base: str | None, expected: list[str]
) -> None:
    req = zfs.ZfsSendRequest(
        job_name="j", action="dump", target="snap", base=base, raw=raw
    )
    assert req._build_argv(_ctx(server_is_sender=True)) == expected


def test_recv_argv_is_fixed_append_only_policy() -> None:
    req = zfs.ZfsRecvRequest(job_name="j", action="dump")
    assert req._build_argv(_ctx(server_is_sender=False)) == [
        "zfs", "receive", "-s", "-u",
        "-o", "readonly=on", "-o", "canmount=noauto",
        "-x", "net.clan-destiny.backups:received_at",
        "tank/backup",
    ]


def test_recv_argv_strips_received_at_from_the_stream() -> None:
    # safety #1: the recv MUST `-x` the trusted-time namespace so a forged
    # received_at can never ride in via `zfs send -p` (snapshot- OR dataset-level
    # — a dataset value would be inherited by every unstamped snapshot, AR-2§2.7).
    argv = zfs.ZfsRecvRequest(job_name="j", action="dump")._build_argv(
        _ctx(server_is_sender=False)
    )
    assert argv[argv.index("-x") + 1] == zfs.RECEIVED_AT_PROP


def test_recv_abort_argv() -> None:
    req = zfs.ZfsRecvRequest(job_name="j", action="dump", abort=True)
    assert req._build_argv(_ctx(server_is_sender=False)) == [
        "zfs", "receive", "-A", "tank/backup",
    ]


def test_resume_send_carries_only_the_token() -> None:
    req = zfs.ZfsSendRequest(
        job_name="j", action="dump", resume_token="1-abc-def-012"
    )
    assert req._build_argv(_ctx(server_is_sender=True)) == [
        "zfs", "send", "-t", "1-abc-def-012",
    ]


def test_send_requires_a_target_when_not_resuming() -> None:
    req = zfs.ZfsSendRequest(job_name="j", action="dump")
    with pytest.raises(zfs.ZfsValidationError, match="requires a target"):
        req._build_argv(_ctx(server_is_sender=True))


def test_retention_request_has_no_build_argv() -> None:
    # retention is not an argv op — it runs via run_retention (AR-2§3.6).
    assert not hasattr(zfs.ZfsRetentionRequest, "_build_argv")


# --------------------------------------------------------------------------- #
# AR-2§7.1 — dataset pinning / containment (the newline case is load-bearing)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad",
    ["a/b", "a@b", "a#b", "a b", "-a", "snap\n", "snap\nx", "", "a\tb"],
    ids=["slash", "at", "hash", "space", "leading-dash",
         "trailing-newline", "embedded-newline", "empty", "tab"],
)
def test_short_name_rejects_escapes(bad: str) -> None:
    with pytest.raises(ValueError):
        zfs.ZfsSendRequest(job_name="j", action="dump", target=bad)


def test_pinned_dataset_comes_from_ctx_not_request() -> None:
    # No request field can make `pinned` differ from the ctx's pinned dataset.
    req = zfs.ZfsSendRequest(job_name="j", action="dump", target="snap")
    argv = req._build_argv(_ctx(server_is_sender=True))
    assert argv[-1] == "tank/backup@snap"


# --------------------------------------------------------------------------- #
# AR-2§7.1 — decode (extra='forbid' makes op/field exclusion structural)
# --------------------------------------------------------------------------- #


def test_decode_roundtrip_picks_member_by_op() -> None:
    m = zfs.ZfsSendRequest(
        job_name="j", action="dump", target="snap"
    ).encode()
    decoded = zfs.ZfsRequest.decode(m)
    assert isinstance(decoded, zfs.ZfsSendRequest)
    assert decoded.target == "snap"


_TAMPERED_REQUESTS: dict[str, dict[str, object]] = {
    "unknown-op": {"jobName": "j", "action": "dump", "op": "frob"},
    "bad-action": {"jobName": "j", "action": "sideways", "op": "list"},
    "recv-smuggles-target": {
        "jobName": "j",
        "action": "dump",
        "op": "recv",
        "target": "s",
    },
    "list-foreign-field": {
        "jobName": "j",
        "action": "dump",
        "op": "list",
        "raw": True,
    },
    "stale-rollback-key": {
        "jobName": "j",
        "action": "dump",
        "op": "recv",
        "rollback": True,
    },
    "newline-target": {
        "jobName": "j",
        "action": "dump",
        "op": "send",
        "target": "snap\n",
    },
    "strict-number-for-str": {"jobName": 7, "action": "dump", "op": "list"},
}


@pytest.fixture(
    params=tuple(_TAMPERED_REQUESTS.values()), ids=tuple(_TAMPERED_REQUESTS)
)
def tampered_marker(request: pytest.FixtureRequest) -> str:
    payload = json.dumps(request.param).encode()
    body = base64.urlsafe_b64encode(payload).decode("ascii")
    return zfs.REQUEST_PREFIX + body


def test_decode_rejects_tampering(tampered_marker: str) -> None:
    with pytest.raises(ValueError):
        zfs.ZfsRequest.decode(tampered_marker)


def test_decode_rejects_bad_base64_and_prefix() -> None:
    with pytest.raises(ValueError):
        zfs.ZfsRequest.decode("clan-destiny-backups-request:!!!notb64!!!")
    with pytest.raises(ValueError):
        zfs.ZfsRequest.decode("wrong-prefix:" + base64.urlsafe_b64encode(
            b"{}").decode())


def test_send_resume_token_xor_target_validator() -> None:
    with pytest.raises(pydantic.ValidationError):
        zfs.ZfsSendRequest(
            job_name="j", action="dump", target="snap",
            resume_token="1-a-b-c",
        )


# --------------------------------------------------------------------------- #
# AR-2§7.1 — resume-token server-side pin (assert_resume_token_targets)
# --------------------------------------------------------------------------- #


def _completed(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["zfs"], returncode=rc, stdout=out, stderr=err
    )


RESUME_TOKEN = "1-a-b-c"


def _is_resume_dryrun(argv: list[str], **kwargs: object) -> bool:
    return argv == ["zfs", "send", "-nvP", "-t", RESUME_TOKEN]


def test_resume_token_pin_accepts_pinned_dataset() -> None:
    dryrun = "incremental tank/backup@a tank/backup@b\nsize 123\n"
    expect(subprocess).run.with_args_validator(_is_resume_dryrun).and_return(
        _completed(0, dryrun)
    ).once()
    zfs.assert_resume_token_targets(RESUME_TOKEN, "tank/backup")  # no raise


def test_resume_token_pin_rejects_other_dataset() -> None:
    dryrun = "full tank/secret@a tank/secret@b\nsize 9\n"
    expect(subprocess).run.with_args_validator(_is_resume_dryrun).and_return(
        _completed(0, dryrun)
    ).once()
    with pytest.raises(
        zfs.ZfsValidationError, match="does not reference the pinned dataset"
    ):
        zfs.assert_resume_token_targets(RESUME_TOKEN, "tank/backup")


def test_resume_token_pin_rejects_stale_token() -> None:
    expect(subprocess).run.with_args_validator(_is_resume_dryrun).and_return(
        _completed(1, "", "no such token")
    ).once()
    with pytest.raises(
        zfs.ZfsValidationError, match="invalid or stale"
    ):
        zfs.assert_resume_token_targets(RESUME_TOKEN, "tank/backup")


def test_resume_token_pin_rejects_when_dryrun_names_nothing() -> None:
    expect(subprocess).run.with_args_validator(_is_resume_dryrun).and_return(
        _completed(0, "size 0\n")
    ).once()
    with pytest.raises(zfs.ZfsValidationError):
        zfs.assert_resume_token_targets(RESUME_TOKEN, "tank/backup")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("incremental tank/a@s1 tank/a@s2", ["tank/a@s1", "tank/a@s2"]),
        ("full tank/a@s2\nsize 9", ["tank/a@s2"]),
        ("size 9\nnothing here", []),
        ("a@s no/slash@here", ["no/slash@here"]),  # needs both / and @
    ],
    ids=["incremental", "full", "no-dataset", "needs-slash-and-at"],
)
def test_datasets_named_in_send_dryrun(text: str, expected: list[str]) -> None:
    assert zfs._datasets_named_in_send_dryrun(text) == expected


# --------------------------------------------------------------------------- #
# AR-2§7.1 — receive-time stamping helpers (pure)
# --------------------------------------------------------------------------- #


def test_received_at_set_argv() -> None:
    assert zfs.received_at_set_argv("tank/backup", "snap", 1700000000) == [
        "zfs", "set",
        "net.clan-destiny.backups:received_at=1700000000",
        "tank/backup@snap",
    ]


@pytest.mark.parametrize(
    ("short", "expected_ok"),
    [
        ("clan-destiny-backups:host.example.fr:20260625T010203Z", True),
        ("clan-destiny-backups:siteA:20260101T000000Z", True),
        ("clan-destiny-backups:a-b-c.d:20260101T000000Z", True),
        ("sanoid_frequently_2026", False),  # foreign
        ("clan-destiny-backups:host:not-a-timestamp", False),
    ],
    ids=["fqdn-dots", "simple", "fqdn-hyphens", "foreign", "bad-ts"],
)
def test_parse_sync_snap_epoch(short: str, expected_ok: bool) -> None:
    epoch = zfs.parse_sync_snap_epoch(short)
    assert (epoch is not None) is expected_ok
    if expected_ok:
        assert epoch is not None
        # round-trips to the same UTC stamp.
        ts = short.rsplit(":", 1)[-1]
        assert datetime.datetime.fromtimestamp(
            epoch, tz=datetime.timezone.utc
        ).strftime("%Y%m%dT%H%M%SZ") == ts


def test_parse_sync_snap_epoch_honours_custom_prefix() -> None:
    short = "tenant-x:host:20260101T000000Z"
    assert zfs.parse_sync_snap_epoch(short, prefix="clan-destiny-backups:") is None
    assert zfs.parse_sync_snap_epoch(short, prefix="tenant-x:") is not None


# --------------------------------------------------------------------------- #
# AR-2§7.1.1 — GFS retention selection (count-based, forge-resistant)
# --------------------------------------------------------------------------- #

_DAY = 86400


def _snap(
    txg: int, received_at: int | None, *, creation: int = 0, short: str | None = None
) -> zfs.Snapshot:
    name_short = short if short is not None else f"clan-destiny-backups:h:s{txg}"
    return zfs.Snapshot(
        name=f"tank/backup@{name_short}",
        short=name_short,
        guid=str(txg),
        createtxg=txg,
        creation=creation,
        received_at=received_at,
    )


def _evicted_shorts(snaps: tuple[zfs.Snapshot, ...], **policy: object) -> set[str]:
    return {s.short for s in zfs.select_for_retention(snaps, **policy)}  # type: ignore[arg-type]


def test_all_zero_policy_keeps_only_the_createtxg_newest_base() -> None:
    base_epoch = 1_700_000_000
    snaps = tuple(
        _snap(i, base_epoch + i * _DAY) for i in range(1, 6)
    )
    evicted = _evicted_shorts(snaps)
    # everything but the createtxg-newest (s5) is evicted.
    assert evicted == {"clan-destiny-backups:h:s1", "clan-destiny-backups:h:s2",
                       "clan-destiny-backups:h:s3", "clan-destiny-backups:h:s4"}


def test_keep_daily_keeps_one_per_recent_day() -> None:
    base = 1_700_000_000
    # 5 snapshots on 5 distinct days.
    snaps = tuple(_snap(i, base + i * _DAY) for i in range(1, 6))
    # keep_daily=2 -> keep newest two days (s5, s4); s5 is also the base.
    evicted = _evicted_shorts(snaps, keep_daily=2)
    assert "clan-destiny-backups:h:s5" not in evicted
    assert "clan-destiny-backups:h:s4" not in evicted
    assert "clan-destiny-backups:h:s3" in evicted


def test_forging_creation_does_not_change_eviction() -> None:
    # The v2 data-loss regression guard (AR-2§2.7/AR-2§7.1.1): retention reads
    # `received_at`, never the sender-authored `creation`. The attacker snapshot
    # has the highest createtxg and an honest received_at (≈now) but a wildly
    # forged creation — forging it must change NOTHING.
    base = 1_700_000_000
    honest = [_snap(i, base + i * _DAY) for i in range(1, 4)]

    def run_with_creation(forged_creation: int) -> set[str]:
        attacker = _snap(
            99, base + 3 * _DAY, creation=forged_creation,
            short="clan-destiny-backups:evil:atk",
        )
        return _evicted_shorts(tuple(honest + [attacker]), keep_daily=2)

    far_future = run_with_creation(2_000_000_000)
    far_past = run_with_creation(1)
    assert far_future == far_past  # creation is inert


def test_bucketing_moves_with_received_at() -> None:
    # The converse of the forge test: varying received_at DOES move the buckets,
    # so the eviction set differs even though the snapshot set is otherwise the
    # same. (creation, by contrast, is inert — test above.)
    base = 1_700_000_000
    same_day = tuple(_snap(i, base) for i in range(1, 4))
    spread = tuple(_snap(i, base + i * _DAY) for i in range(1, 4))
    ev_same = _evicted_shorts(same_day, keep_daily=2)
    ev_spread = _evicted_shorts(spread, keep_daily=2)
    # same-day: the day's newest (base) + the oldest force-keep survive, so the
    # middle s2 is evicted. spread: budget is spent on the two newest days, so
    # the oldest s1 is evicted. Different evictions => received_at drove buckets.
    assert ev_same == {"clan-destiny-backups:h:s2"}
    assert ev_spread == {"clan-destiny-backups:h:s1"}
    assert ev_same != ev_spread


def test_unstamped_snapshot_is_always_kept() -> None:
    base = 1_700_000_000
    snaps = (
        _snap(1, base),
        _snap(2, None),  # unstamped — a stamp that failed
        _snap(3, base + _DAY),
    )
    evicted = _evicted_shorts(snaps, keep_last=1)
    assert "clan-destiny-backups:h:s2" not in evicted  # fail-safe kept


def test_dataset_level_forge_cannot_evict_unstamped_history() -> None:
    # safety #1 / MAJOR 1: a DATASET-level forged received_at would be INHERITED
    # by every unstamped snapshot, making the honest "unstamped → always kept"
    # cohort (AR-2§2.7/AR-2§3.7) appear stamped and thus evictable. The recv `-x` strip +
    # from_row's "-"/non-int → None keep that cohort GENUINELY unstamped, and
    # select_for_retention then NEVER evicts an unstamped snapshot — no matter the
    # attacker's stamped snapshot, its forged times, or the policy. The honest
    # cohort is untouchable by construction.
    honest = tuple(_snap(i, None) for i in range(1, 5))  # honest, unstamped
    attacker = _snap(
        99, 1_700_000_000, creation=2_000_000_000,
        short="clan-destiny-backups:evil:atk",
    )
    snaps = honest + (attacker,)
    for policy in (
        {},
        {"keep_last": 1},
        {"keep_daily": 7, "keep_weekly": 4, "keep_monthly": 12, "keep_yearly": 3},
    ):
        evicted = {
            s.short
            for s in zfs.select_for_retention(snaps, name_prefix=None, **policy)  # type: ignore[arg-type]
        }
        assert not ({s.short for s in honest} & evicted), (policy, evicted)


def test_no_clock_at_prune_time_is_pure() -> None:
    base = 1_700_000_000
    snaps = tuple(_snap(i, base + i * _DAY) for i in range(1, 6))
    a = zfs.select_for_retention(snaps, keep_daily=2)
    b = zfs.select_for_retention(snaps, keep_daily=2)
    assert [s.name for s in a] == [s.name for s in b]


def test_oldest_snapshot_force_keep_restic_parity() -> None:
    # snapshot_policy.go:254-256: while a budgeted bucket still has room, the
    # OLDEST snapshot is force-kept even if it shares a period with a newer kept
    # snapshot. Three snaps in ONE day, keep_daily=2: the day's newest (also the
    # base) is kept, the oldest is force-kept (room remains), the middle goes.
    base = 1_700_000_000
    snaps = tuple(_snap(i, base) for i in range(1, 4))  # all same day
    kept = {s.short for s in snaps} - _evicted_shorts(snaps, keep_daily=2)
    assert "clan-destiny-backups:h:s3" in kept  # newest (base)
    assert "clan-destiny-backups:h:s1" in kept  # oldest force-keep
    assert "clan-destiny-backups:h:s2" not in kept


def test_prefix_scope_excludes_foreign_then_includes_all() -> None:
    base = 1_700_000_000
    foreign = _snap(2, base + _DAY, short="sanoid_hourly_x")
    ours = _snap(1, base, short="clan-destiny-backups:h:s1")
    newest = _snap(3, base + 2 * _DAY, short="clan-destiny-backups:h:s3")
    snaps = (ours, foreign, newest)
    # prefix-scoped (dump-push): foreign never selected.
    evicted_scoped = _evicted_shorts(snaps, name_prefix="clan-destiny-backups:")
    assert "sanoid_hourly_x" not in evicted_scoped
    # name_prefix=None (dump-pull): all in scope; keep only the base (s3).
    evicted_all = _evicted_shorts(snaps, name_prefix=None)
    assert "sanoid_hourly_x" in evicted_all


def test_iso_week_boundary_keying() -> None:
    # 2020-12-31 and 2021-01-01 share ISO week 2020-W53; an adjacent week differs.
    def epoch(y: int, m: int, d: int) -> int:
        return int(datetime.datetime(
            y, m, d, tzinfo=datetime.timezone.utc).timestamp())

    dec31 = zfs._period_keys(epoch(2020, 12, 31))
    jan01 = zfs._period_keys(epoch(2021, 1, 1))
    assert dec31[1] == jan01[1]  # same ISO weekly key (iso year 2020)
    assert dec31[0] != jan01[0]  # different daily
    assert dec31[3] != jan01[3]  # different calendar year
    next_week = zfs._period_keys(epoch(2021, 1, 8))
    assert next_week[1] != jan01[1]


def test_negative_retention_counts_rejected_at_model() -> None:
    with pytest.raises(pydantic.ValidationError):
        config.ZfsRetention(keep_daily=-1)


# --------------------------------------------------------------------------- #
# AR-2§7.2 — inventory parsing + GUID matching
# --------------------------------------------------------------------------- #


def _row(name: str, guid: str, txg: str, creation: str, recv: str, tok: str) -> str:
    return f"{name}\t{guid}\t{txg}\t{creation}\t{recv}\t{tok}"


def test_inventory_reads_token_from_filesystem_row() -> None:
    stdout = "\n".join([
        _row("tank/backup", "0", "1", "1", "-", "1-aa-bb-cc"),  # fs row: token
        _row("tank/backup@s1", "100", "2", "10", "1700000000", "-"),
        _row("tank/backup@s2", "200", "3", "20", "-", "-"),
        _row("tank/other@x", "999", "9", "9", "-", "-"),  # ignored (not pinned)
    ])
    inv = zfs.DatasetInventory.from_zfs_list(stdout, pinned_dataset="tank/backup")
    assert inv.resume_token == "1-aa-bb-cc"
    assert {s.short for s in inv.snapshots} == {"s1", "s2"}
    s1 = next(s for s in inv.snapshots if s.short == "s1")
    assert s1.received_at == 1700000000
    s2 = next(s for s in inv.snapshots if s.short == "s2")
    assert s2.received_at is None  # '-' => unstamped


def test_inventory_empty_for_absent_dataset() -> None:
    inv = zfs.DatasetInventory.from_zfs_list("", pinned_dataset="tank/backup")
    assert inv.snapshots == ()
    assert inv.resume_token is None


def test_from_row_forged_non_int_received_at_is_unstamped_kept() -> None:
    # safety #1 belt-and-suspenders: a forged received_at that somehow rode in
    # despite the `-x` strip parses to None (unstamped) rather than crashing
    # int() in run_retention — and unstamped is the always-KEPT fail-safe, so a
    # forge cannot evict honest history this way either.
    stdout = "\n".join([
        _row("tank/backup", "0", "1", "1", "-", "-"),
        _row("tank/backup@evil", "100", "2", "10", "not-a-number", "-"),
    ])
    inv = zfs.DatasetInventory.from_zfs_list(stdout, pinned_dataset="tank/backup")
    evil = next(s for s in inv.snapshots if s.short == "evil")
    assert evil.received_at is None
    # ...and select_for_retention keeps it (fail-safe), so it is never evicted.
    assert evil not in zfs.select_for_retention(
        inv.snapshots, keep_last=0, name_prefix=None
    )


def test_most_recent_common_picks_newest_by_createtxg() -> None:
    src = zfs.DatasetInventory(snapshots=(
        zfs.Snapshot("d@a", "a", "G1", 1, 1, None),
        zfs.Snapshot("d@b", "b", "G2", 5, 5, None),  # newest common by txg
        zfs.Snapshot("d@c", "c", "G3", 9, 9, None),  # not on dest
    ))
    dst = zfs.DatasetInventory(snapshots=(
        zfs.Snapshot("e@a", "a", "G1", 2, 2, None),
        zfs.Snapshot("e@b", "b", "G2", 7, 7, None),
    ))
    common = src.most_recent_common(dst)
    assert common is not None and common.guid == "G2"


def test_most_recent_common_none_when_no_shared_guid() -> None:
    src = zfs.DatasetInventory(snapshots=(
        zfs.Snapshot("d@a", "a", "G1", 1, 1, None),
    ))
    dst = zfs.DatasetInventory(snapshots=(
        zfs.Snapshot("e@z", "z", "G9", 1, 1, None),
    ))
    assert src.most_recent_common(dst) is None
