# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The ZFS transport — the request wire model, the server-side argv builder,
the client inventory model, and GFS retention selection (spec AR-2§2, AR-2§3).

Mirrors rsync.py's split: client builders and the server-side default-deny
validator live together so their rules stay in sync (AR-2§3.6). Each request class's
`_build_argv` (pure) is the security-critical analogue of
rsync.validate_server_command; unlike rsync, the client never supplies a raw argv —
the agent builds it from a validated, dataset-pinned structured request (AR-2§3.4), so
default-deny is structural. `serve` wraps `_build_argv` with readiness + bootstrap +
exec/subprocess; the agent dispatches via `req.serve(ctx)` with no type `match`.

Two deliberate type choices (AR-2§3.4):
  * The **request** is UNTRUSTED wire input decoded on the server's forced-command
    boundary, so it is a pydantic discriminated union (`ZfsListRequest` /
    `ZfsSendRequest` / `ZfsRecvRequest` / `ZfsRetentionRequest`, discriminated on
    `op`). `strict=True` + `extra="forbid"` reject type coercion AND unknown keys,
    and the per-op split makes "recv carries no send fields" a STRUCTURAL decode
    rejection rather than a runtime check in `_build_argv`. Its base is its OWN
    BaseModel, NOT config.BaseModel — the wire protocol and the on-disk config are
    different domains and must not be coupled.
  * The **inventory** (Snapshot / DatasetInventory) is parsed from our OWN trusted
    `zfs list` output, so it is a plain frozen dataclass with classmethod
    constructors (`Snapshot.from_row`, `DatasetInventory.from_zfs_list`).

Definitions are ordered caller-before-callee (the step-down rule), except where
Python forces a name to exist before its use as a field type or base class (the
`_validate_*`/`ShortName`/`ResumeToken` helpers precede the models; `Snapshot`
precedes `DatasetInventory`).

The agent `recv` is unconditionally append-only — `zfs receive -s -u -o
readonly=on -o canmount=noauto`, no `-F` — and served only for dump (restore-pull
unsupported).

Three load-bearing details (AR-2§3.4, AR-2§3.6, AR-2§2.7):
  * Name/token validators use `re.fullmatch`, not `$`-anchored `re.match`: `$`
    matches before a trailing newline, so a `re.match`-validated `target` could
    carry a trailing '\\n' into `f"{pinned}@{target}"`. `_RESUME_TOKEN` matches the
    real token grammar `<dec>-<hex>-<hex>-<hex>` (openzfs `libzfs_sendrecv.c:1541`,
    `sscanf("%u-%llx-%llx-")`) — a token is not plain hex.
  * A resume `send -t <token>` is the one op whose dataset is NOT on the argv —
    `zfs send -t` derives it from inside the (unauthenticated) token. So the agent
    re-pins it server-side via `assert_resume_token_targets` before the send; the
    charset gate above is only a cheap shape check, not the security boundary (AR-2§3.6).
  * Retention is GFS (Grandfather-Father-Son), COUNT-based (`select_for_retention`,
    ported from restic's `ApplyPolicy`,
    `~/src/golang/restic/internal/data/snapshot_policy.go:189-310`). Calendar
    periods bucket on the server-stamped `received_at` (the receiver's clock,
    unforgeable by the sender — AR-2§2.7), NOT the sender-authored `creation`;
    `createtxg` (receiver-assigned, unspoofable) sets iteration order and the
    always-kept base. The restic `retention` duration string stays a B2 concept;
    zfs jobs carry a structured `ZfsRetention` object (AR-2§4.3.1).
"""

import base64
import dataclasses
import datetime
import os
import re
import subprocess
import sys
import time

from typing import Annotated, Literal, NoReturn, Self

import pydantic
from pydantic import ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

from clan_destiny.backups import config
from clan_destiny.backups.protocol import REQUEST_PREFIX

# Advisory only: warn if a sync-snap's name time and the receiver's clock differ by
# more than this — an inter-host clock-drift signal, not a security control (AR-2§2.5.1).
_CLOCK_DRIFT_WARN_S = 300

# The sync-snapshot name prefix (AR-2§2.2), default value for cfg.zfs.sync_snap_prefix.
# Load-bearing: the dump-push (agent) retention only ever prunes snapshots that
# carry it, so foreign snapshots (sanoid's, the source's own) are never eligible for
# deletion (AR-2§2.7, AR-2§3.7). It ends with the `:` field delimiter (AR-2§2.2): the sync-snap
# name is `<prefix><fqdn>:<YYYYMMDDThhmmssZ>`, three `:`-fields (the fqdn and the
# ISO-basic UTC timestamp carry no `:`).
SYNC_SNAP_PREFIX = "clan-destiny-backups:"

# The per-snapshot, server-stamped receive time (AR-2§2.7). The RECEIVING side sets it
# with its OWN clock right after a successful receive (`received_at_set_argv`), so
# it is UNFORGEABLE by the sending party — this is what GFS retention buckets on,
# instead of the sender-authored `creation`. It is a *user* property (settable on a
# snapshot, and on a `readonly=on` dataset, because it is a DSL metadata op, not a
# POSIX write — openzfs `lib/libzfs/libzfs_dataset.c:873-898`). INVARIANT: the tool
# sets it ONLY on snapshots, NEVER on the dataset — so the value `zfs list -o` shows
# for a snapshot is its own local stamp (user props are "always inherited",
# `zfsprops.7`, so a dataset-level value would shadow snapshots; we never create one).
# FIXED constant, deliberately NOT derived from sync_snap_prefix (AR-2§4.6) — that
# prefix is fleet-identity / tenancy-scoped and may vary, while this trusted-time
# namespace must stay stable across a prefix/tenant change (else prior stamps orphan
# to unstamped → kept forever, AR-2§2.7). Do not DRY it against sync_snap_prefix.
RECEIVED_AT_PROP = "net.clan-destiny.backups:received_at"

# The single column set used by both the `list` op and the retention listing.
# `-t filesystem,snapshot` is REQUIRED so the dataset's own row carries
# `receive_resume_token` (the property lives on the filesystem/volume, never on a
# snapshot — openzfs `module/zcommon/zfs_prop.c:619-622`).
_LIST_COLUMNS = f"name,guid,createtxg,creation,{RECEIVED_AT_PROP},receive_resume_token"

# A ZFS short snapshot name: no '/', '@', '#', whitespace, or leading '-'.
# Matched with re.fullmatch (NOT `$`, which matches before a trailing newline).
_SHORT_SNAP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*")
# A real resume token is "<version:dec>-<fletcher4:hex>-<nvlistlen:hex>-<payload:hex>"
# (openzfs `lib/libzfs/libzfs_sendrecv.c:1541`, `sscanf("%u-%llx-%llx-")`) — NOT
# plain hex. This charset gate is only a cheap shape check; the AUTHORITATIVE guard
# is the server-side dataset-pin validation in `assert_resume_token_targets` (AR-2§3.6).
_RESUME_TOKEN = re.compile(r"[0-9]+-[0-9a-f]+-[0-9a-f]+-[0-9a-f]+")


class ZfsValidationError(Exception):
    pass


# ---- the structured request (AR-2§3.4) — untrusted, pydantic discriminated union -
#
# Forced to precede their users: the `_validate_*` helpers back the ShortName /
# ResumeToken field types, which the models reference at class-definition time.


def _validate_short(value: str) -> str:
    # fullmatch, not match: reject a trailing/embedded newline that `$` would allow.
    if not _SHORT_SNAP.fullmatch(value):
        raise ValueError(f"bad snapshot short name: {value!r}")
    return value


def _validate_token(value: str) -> str:
    if not _RESUME_TOKEN.fullmatch(value):
        raise ValueError("bad resume token")
    return value


ShortName = Annotated[str, pydantic.AfterValidator(_validate_short)]
ResumeToken = Annotated[str, pydantic.AfterValidator(_validate_token)]


# ---- the serve context (AR-2§3.10) — what each op's serve() needs from the agent --
#
# Built by the agent AFTER the shared AR-1§3.3 steps 1-5: it bundles the config/job
# values an op needs, so the request classes never reach into config/job themselves
# (the per-op `serve` takes only this context, AR-2§3.4). Defined before the request
# classes because their serve()/_build_argv() signatures reference it. The per-op
# argv construction lives in each request class's `_build_argv` (pure, testable,
# AR-2§7.1); `serve` wraps it with readiness/bootstrap/exec; the agent dispatches via
# `req.serve(ctx)` — no type `match` (AR-2§3.6).


@dataclasses.dataclass(frozen=True)
class ServeContext:
    pinned_dataset: str           # job.remote_path (config, NEVER the request, AR-2§3.5)
    server_is_sender: bool        # the AR-1§3.5 matrix for (action, direction)
    sync_snap_prefix: str         # cfg.zfs.sync_snap_prefix (AR-2§4) — retention scope
    retention_policy: config.ZfsRetention | None  # job.zfs_retention (AR-2§4.3.1)


class ZfsRequest(pydantic.BaseModel):
    # The wire-protocol domain — deliberately NOT config.BaseModel (the config-file
    # domain). A change to the on-disk config base must never silently alter the
    # SSH request format, so this base carries its own config: camelCase aliases
    # (jobName/resumeToken), frozen + strict, populate_by_name so the client can
    # construct by field name, and extra='forbid' so a field foreign to the op is
    # rejected at decode (structural default-deny, AR-2§3.4). `op` is the discriminator.
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        frozen=True,
        strict=True,
        extra="forbid",
    )

    job_name: str
    action: Literal["dump", "restore"]

    def encode(self) -> str:
        """Serialize to the wire marker (camelCase JSON, base64url, prefixed)."""
        request = self.model_dump_json(by_alias=True, exclude_none=True)
        body = base64.urlsafe_b64encode(request.encode()).decode("ascii")
        return REQUEST_PREFIX + body

    # ZfsRequestT (union) is defined below; quoted fwd ref until py3.14/PEP 649.
    @classmethod
    def decode(cls, marker: str) -> "ZfsRequestT":
        """Decode a marker into the concrete op subtype via _REQUEST_ADAPTER (the
        `op` discriminator picks the member model). Raises ValueError on any shape
        problem — pydantic's ValidationError is wrapped so callers catch one
        exception type (the agent maps it to the normative decode error, AR-2§3.2)."""
        if not marker.startswith(REQUEST_PREFIX):
            raise ValueError("missing request prefix")
        try:
            raw = base64.urlsafe_b64decode(marker[len(REQUEST_PREFIX) :].encode())
            return _REQUEST_ADAPTER.validate_json(raw)
        except (pydantic.ValidationError, ValueError) as ex:
            raise ValueError(f"undecodable zfs request: {ex}") from ex

    def serve(self, ctx: ServeContext) -> NoReturn:
        """Readiness + bootstrap + build argv + execute, for ONE op (AR-2§3.10).
        Overridden per op — this polymorphism is what removes the agent's type
        `match` (AR-2§3.6). Raises ZfsValidationError on any authz/validation failure
        (the agent maps it to `_fail`); otherwise exits via os.execvp or SystemExit.
        Never returns. zfs.py never imports the agent's click/_fail — the agent
        shell owns error reporting (the AR-2§3.4 domain split)."""
        raise NotImplementedError


class ZfsListRequest(ZfsRequest):
    op: Literal["list"] = "list"

    def _build_argv(self, ctx: ServeContext) -> list[str]:
        return list_argv(ctx.pinned_dataset)

    def serve(self, ctx: ServeContext) -> NoReturn:
        if not parent_exists(ctx.pinned_dataset):
            raise ZfsValidationError("remote dataset parent does not exist")
        if not dataset_exists(ctx.pinned_dataset):
            raise SystemExit(0)  # positive bootstrap signal (absent leaf, AR-2§3.3)
        os.execvp("zfs", self._build_argv(ctx))


class ZfsRetentionRequest(ZfsRequest):
    op: Literal["retention"] = "retention"

    def serve(self, ctx: ServeContext) -> NoReturn:
        # Permitted only on the dump-push server (the backup owner), AR-2§2.7.
        if ctx.server_is_sender or self.action != "dump":
            raise ZfsValidationError(
                "retention is only permitted on the dump-push server")
        if not dataset_exists(ctx.pinned_dataset):
            raise ZfsValidationError("remote dataset does not exist")
        run_retention(
            ctx.pinned_dataset,
            policy=ctx.retention_policy,
            name_prefix=ctx.sync_snap_prefix,
        )  # exits


class ZfsSendRequest(ZfsRequest):
    op: Literal["send"] = "send"
    target: ShortName | None = None  # snapshot to send (None only with a token)
    base: ShortName | None = None  # incremental source, or None for a full send
    raw: bool = False  # -w
    resume_token: ResumeToken | None = None  # send -t <token>

    @pydantic.model_validator(mode="after")
    def _resume_is_exclusive(self) -> Self:
        if self.resume_token is not None and (
            self.target or self.base or self.raw
        ):
            raise ValueError("a resume send carries only a token")
        return self

    def _build_argv(self, ctx: ServeContext) -> list[str]:
        # Pure (testable, AR-2§7.1): direction gate + dataset pinning + flag closure.
        if not ctx.server_is_sender:  # the exfil/flip boundary (AR-2§3.6)
            raise ZfsValidationError(
                "server is not the sender for this action/direction")
        if self.resume_token is not None:
            # Resume carries ONLY the token; its dataset is re-pinned in serve()
            # via assert_resume_token_targets before exec (AR-2§3.6).
            return ["zfs", "send", "-t", self.resume_token]
        if self.target is None:
            raise ZfsValidationError("send requires a target snapshot")
        argv = ["zfs", "send", "-c", "-L"]
        if self.raw:
            argv.append("-w")
        if self.base is not None:
            argv += ["-i", f"@{self.base}"]
        argv.append(f"{ctx.pinned_dataset}@{self.target}")
        return argv

    def serve(self, ctx: ServeContext) -> NoReturn:
        if not dataset_exists(ctx.pinned_dataset):
            raise ZfsValidationError("remote dataset does not exist")
        argv = self._build_argv(ctx)  # gate + construct; raises before any side effect
        if self.resume_token is not None:
            assert_resume_token_targets(self.resume_token, ctx.pinned_dataset)
        os.execvp("zfs", argv)


class ZfsRecvRequest(ZfsRequest):
    op: Literal["recv"] = "recv"
    abort: bool = False  # -A (resume reset, AR-2§2.6). NO `rollback`/`-F` field —
    #                    # the agent recv is unconditionally append-only (AR-2§3.6).

    def _build_argv(self, ctx: ServeContext) -> list[str]:
        # Pure (testable, AR-2§7.1): mirror gate + dump-only + append-only argv.
        if ctx.server_is_sender:
            raise ZfsValidationError(
                "server is not the receiver for this action/direction")
        if self.action != "dump":  # restore-pull is unsupported (AR-2§2.5.3)
            raise ZfsValidationError(
                "server receive is only permitted for dump (restore-pull is "
                "unsupported)")
        if self.abort:
            return ["zfs", "receive", "-A", ctx.pinned_dataset]
        return [
            "zfs", "receive", "-s", "-u",
            "-o", "readonly=on", "-o", "canmount=noauto",
            # Strip the trusted-time namespace from the stream (safety #1): a
            # compromised sender could `zfs send -p` a forged received_at on the
            # source snapshot OR dataset; once received, a dataset-level value is
            # INHERITED by every unstamped snapshot, making honest "unstamped →
            # kept" history evictable (AR-2§2.7/AR-2§3.7). `-x` makes RECEIVED_AT_PROP
            # authoritative-by-construction — only the server-side `zfs set` ever
            # writes it.
            "-x", RECEIVED_AT_PROP,
            ctx.pinned_dataset,
        ]

    def serve(self, ctx: ServeContext) -> NoReturn:
        if not parent_exists(ctx.pinned_dataset):
            raise ZfsValidationError("remote dataset parent does not exist")
        argv = self._build_argv(ctx)  # mirror gate + dump-only check (pure)
        if self.abort:
            os.execvp("zfs", argv)  # `receive -A`: instant, no stream — plain exec
        # dump receive: the AR-2§3.8 subprocess carve-out — fd-inheriting receive + the
        # post-receive received_at stamp (AR-2§2.7); the agent must survive to stamp.
        run_recv_and_stamp(
            argv,
            pinned_dataset=ctx.pinned_dataset,
            sync_snap_prefix=ctx.sync_snap_prefix,
        )  # exits


# The discriminated union and its adapter. `|` (PEP 604) over typing.Union. The
# adapter wraps the union (not a BaseModel) so it gains .validate_json(); the `op`
# discriminator selects the member model in one tagged pass (built once at import).
ZfsRequestT = (
    ZfsListRequest | ZfsSendRequest | ZfsRecvRequest | ZfsRetentionRequest
)
_REQUEST_ADAPTER: TypeAdapter[ZfsRequestT] = TypeAdapter(
    Annotated[ZfsRequestT, Field(discriminator="op")]
)


def list_argv(pinned_dataset: str) -> list[str]:
    """The exact `zfs list` argv for the `list` op and retention listing (AR-2§3.6)."""
    return [
        "zfs", "list", "-Hp", "-d", "1",
        "-t", "filesystem,snapshot",
        "-o", _LIST_COLUMNS,
        pinned_dataset,
    ]


def assert_resume_token_targets(token: str, pinned_dataset: str) -> None:
    """Server-side re-pin of a client-supplied resume token (AR-2§3.6). `zfs send -t
    <token>` derives its source dataset/snapshot from the token's own
    (unauthenticated) nvlist — so a compromised client could otherwise name ANY
    dataset on the store. We never trust the token's embedded name: do a dry run
    (`zfs send -nvP -t <token>`, no data moved) and assert the snapshot it WOULD
    send is of `pinned_dataset`. Raises ZfsValidationError otherwise.

    The dry run is a read-only identity probe analogous to `_dataset_exists`
    (AR-2§3.3); it runs before the streaming exec, so the exec-not-subprocess property
    (AR-2§3.8) for the actual transfer is preserved.
    """
    proc = subprocess.run(
        ["zfs", "send", "-nvP", "-t", token],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        raise ZfsValidationError("resume token is invalid or stale")
    prefix = pinned_dataset + "@"
    named = _datasets_named_in_send_dryrun(proc.stdout + proc.stderr)
    if not named or any(not name.startswith(prefix) for name in named):
        raise ZfsValidationError(
            "resume token does not reference the pinned dataset"
        )


def _datasets_named_in_send_dryrun(text: str) -> list[str]:
    """Extract every `<pool>/<...>@<snap>` token from `zfs send -nvP` output. Pure;
    unit-testable against captured fixtures (openzfs `zfs-send.8`, the parsable
    `-P` grammar: `incremental|full|resume <from> <to>` and `size <bytes>`)."""
    found: list[str] = []
    for line in text.splitlines():
        for tok in line.split():
            if "@" in tok and "/" in tok:
                found.append(tok)
    return found


# ---- inventory model (AR-2§2.1) — trusted, parsed from our own `zfs list` ----
#
# Snapshot precedes DatasetInventory: it is referenced in DatasetInventory's field
# annotation at class-definition time.


@dataclasses.dataclass(frozen=True)
class Snapshot:
    name: str  # "<dataset>@<short>"
    short: str
    guid: str
    createtxg: int  # receiver-assigned, monotonic, unspoofable (dsl_dataset.c:1758)
    creation: int  # SENDER-authored, forgeable; kept for diagnostics, NOT for retention
    received_at: int | None  # RECEIVER-stamped epoch (AR-2§2.7); None if unstamped

    @classmethod
    def from_row(
        cls, name: str, guid: str, createtxg: str, creation: str, received_at: str
    ) -> Self:
        """Build from one `-Hp` (tab-split) snapshot row of the `list` op. A '-' in
        the received_at column (unstamped — a stamp that failed, AR-2§2.7) -> None.
        A non-integer value (a forged received_at that somehow rode in despite the
        `-x` strip, safety #1) is ALSO treated as None (unstamped → kept) rather
        than crashing `int()` in run_retention."""
        try:
            stamp = None if received_at in ("", "-") else int(received_at)
        except ValueError:
            stamp = None
        return cls(
            name=name,
            short=name.split("@", 1)[1],
            guid=guid,
            createtxg=int(createtxg),
            creation=int(creation),
            received_at=stamp,
        )


@dataclasses.dataclass(frozen=True)
class DatasetInventory:
    """One end's view of the pinned dataset: its snapshots plus the dataset-level
    `receive_resume_token` (None unless an interrupted `zfs receive -s` left one,
    AR-2§2.6). The token is read from the FILESYSTEM row, not a snapshot row (AR-2§2.1)."""

    snapshots: tuple[Snapshot, ...] = ()
    resume_token: str | None = None

    @classmethod
    def from_zfs_list(
        cls, stdout: str, *, pinned_dataset: str
    ) -> Self:
        """Parse the output of `list_argv(pinned_dataset)`.

        The row whose name equals `pinned_dataset` is the filesystem row: take its
        `receive_resume_token` ('-'/'' => none). Rows named `<pinned>@<short>` are
        the snapshots. Other rows (child datasets, possible only if non-leaf) are
        ignored — v1 is single-dataset (AR-2§0.4 decision 6). An empty/absent dataset
        yields an empty inventory (the bootstrap signal, AR-2§2.3/AR-2§3.3): the `list`
        op exits 0 with empty stdout when the leaf is absent (AR-2§3.3)."""
        token: str | None = None
        snaps: list[Snapshot] = []
        snap_prefix = pinned_dataset + "@"
        for line in stdout.splitlines():
            if not line:
                continue
            name, guid, createtxg, creation, received_at, tok = line.split("\t")
            if name == pinned_dataset:
                token = None if tok in ("", "-") else tok
                continue
            if not name.startswith(snap_prefix):
                continue
            snaps.append(
                Snapshot.from_row(name, guid, createtxg, creation, received_at)
            )
        return cls(snapshots=tuple(snaps), resume_token=token)

    def most_recent_common(self, other: Self) -> Snapshot | None:
        """Newest of OUR snapshots whose GUID also appears on `other` (AR-2§2.3)."""
        other_guids = {s.guid for s in other.snapshots}
        for snap in sorted(
            self.snapshots, key=lambda s: s.createtxg, reverse=True
        ):
            if snap.guid in other_guids:
                return snap
        return None


# ---- GFS retention selection (AR-2§2.7) — count-based, forge-resistant -------
#
# Ported from restic's ApplyPolicy (~/src/golang/restic/internal/data/
# snapshot_policy.go:189-310): sort newest-first; for each bucket with budget,
# keep one snapshot per period transition and decrement. Three deliberate
# properties (AR-2§2.7):
#   * COUNT-based, no duration windows → the prune reads no clock at prune time.
#     A snapshot's period is computed from its OWN stored `received_at`; two prunes
#     over the same set select the same evictions regardless of when they run.
#   * Calendar periods are bucketed on `received_at` — the RECEIVER's clock at
#     receive, stamped server-side (AR-2§2.7) and UNFORGEABLE by the sending party. NOT
#     on the sender-authored `creation`: bucketing on `creation` let a compromised
#     dump-push client forge distinct periods and consume the whole keep budget,
#     pruning all honest history. `received_at` closes that — the client never
#     chooses it, so it can only ever land a snapshot in the period it was actually
#     pushed in.
#   * Iteration order and the always-kept base use `createtxg` (receiver-assigned,
#     unspoofable). A snapshot with no `received_at` (a stamp that failed) is kept
#     unconditionally (fail-safe: never evict a snapshot whose trusted time is
#     unknown).


def _period_keys(epoch: int) -> tuple[int, int, int, int]:
    """(daily, weekly, monthly, yearly) period ids for a UTC epoch (the snapshot's
    `received_at`). Mirrors restic's ymd / yw(ISO) / ym / y buckers
    (snapshot_policy.go:121-140)."""
    dt = datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc)
    iso = dt.isocalendar()
    return (
        dt.year * 10000 + dt.month * 100 + dt.day,  # daily   YYYYMMDD
        iso[0] * 100 + iso[1],                       # weekly  ISO YYYYWW
        dt.year * 100 + dt.month,                    # monthly YYYYMM
        dt.year,                                     # yearly  YYYY
    )


def select_for_retention(
    snapshots: tuple[Snapshot, ...],
    *,
    keep_last: int = 0,
    keep_daily: int = 0,
    keep_weekly: int = 0,
    keep_monthly: int = 0,
    keep_yearly: int = 0,
    name_prefix: str | None = SYNC_SNAP_PREFIX,
) -> list[Snapshot]:
    """Pure GFS selection for the bounded retention prune (AR-2§2.7, AR-2§3.7). Returns the
    snapshots to EVICT (the complement of the kept set).

    Scope (`name_prefix`): dump-push (agent, server-side) passes SYNC_SNAP_PREFIX
    so only the tool's own sync snapshots are eligible (server-side safety: never
    destroy a foreign snapshot). dump-pull (client, over its dedicated local backup
    of the server's snapshots, which carry no tool prefix) passes name_prefix=None
    so the GFS policy applies to all of them (AR-2§2.7).

    Always keeps the `createtxg`-newest eligible snapshot (the next incremental
    base) regardless of policy — so the chain never breaks. A policy with all
    counts 0 therefore keeps exactly the base. A snapshot with no `received_at`
    (unstamped) is also always kept (fail-safe).
    """
    eligible = [
        s for s in snapshots
        if name_prefix is None or s.short.startswith(name_prefix)
    ]
    if not eligible:
        return []
    # newest-received first (unspoofable order).
    ordered = sorted(eligible, key=lambda s: s.createtxg, reverse=True)
    keep: set[str] = {ordered[0].name}  # always keep the createtxg-newest base
    remaining = {
        "last": keep_last, "daily": keep_daily, "weekly": keep_weekly,
        "monthly": keep_monthly, "yearly": keep_yearly,
    }
    last_seen: dict[str, int | None] = {k: None for k in remaining}
    n = len(ordered)
    for i, snap in enumerate(ordered):
        if snap.received_at is None:
            # Fail-safe: a snapshot whose trusted receive-time is unknown (a stamp
            # that failed, AR-2§2.7) is never evicted. Does not consume bucket budget.
            keep.add(snap.name)
            continue
        daily, weekly, monthly, yearly = _period_keys(snap.received_at)
        vals = {
            "last": i,  # every snapshot is its own "period" => keep the N newest
            "daily": daily, "weekly": weekly, "monthly": monthly, "yearly": yearly,
        }
        for bucket in ("last", "daily", "weekly", "monthly", "yearly"):
            if remaining[bucket] == 0:
                continue
            val = vals[bucket]
            # New period for this bucket (or the oldest snapshot, to maximize
            # history while budget remains — restic snapshot_policy.go:254-256).
            if val != last_seen[bucket] or i == n - 1:
                keep.add(snap.name)
                last_seen[bucket] = val
                # remaining[bucket] is >= 1 here (we `continue`d on == 0 above, and
                # counts are NonNegativeInt — no -1 "keep-all" sentinel), so the
                # decrement is unconditional.
                remaining[bucket] -= 1
    return [s for s in ordered if s.name not in keep]


# ---- receive-time stamping + sync-snap name parsing (AR-2§2.5.1, AR-2§2.7) -------


def received_at_set_argv(pinned_dataset: str, short: str, epoch: int) -> list[str]:
    """`zfs set net.clan-destiny.backups:received_at=<epoch> <pinned>@<short>` — the
    receiver stamps the just-received snapshot with its OWN clock (AR-2§2.7). A user
    property, settable on a snapshot of a `readonly=on` dataset (DSL metadata op,
    openzfs `libzfs_dataset.c:873-898`). Set ONLY on snapshots, never the dataset."""
    return ["zfs", "set", f"{RECEIVED_AT_PROP}={epoch}", f"{pinned_dataset}@{short}"]


def parse_sync_snap_epoch(
    short: str, *, prefix: str = SYNC_SNAP_PREFIX
) -> int | None:
    """Parse the UTC epoch from a sync-snap short name
    `<prefix><fqdn>:<YYYYMMDDThhmmssZ>` (AR-2§2.2) — the SENDER's clock at snapshot
    creation. Used only for the advisory clock-drift WARNING (AR-2§2.5.1); it is
    forgeable and is NOT used for retention. `prefix` is the configured
    `sync_snap_prefix` (AR-2§4.6), defaulting to SYNC_SNAP_PREFIX. Returns None if
    `short` is not a sync-snap name (e.g. a foreign snapshot on a dump-pull
    backup)."""
    if not short.startswith(prefix):
        return None
    # The timestamp is the final ':'-field (ISO-basic UTC; the prefix and fqdn
    # carry no ':'). The trailing `Z` is matched as a literal and we set UTC.
    ts = short.rsplit(":", 1)[-1]
    try:
        dt = datetime.datetime.strptime(ts, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=datetime.timezone.utc
        )
        return int(dt.timestamp())
    except ValueError:
        return None


def retention_destroy_argv(pinned_dataset: str, shorts: list[str]) -> list[str]:
    """`zfs destroy <pinned>@s1,s2,...` for the selected snapshots. Each `short`
    is `_SHORT_SNAP`-shaped (it came from a snapshot of the pinned dataset). Empty
    `shorts` is a programming error (caller skips the destroy)."""
    assert shorts
    return ["zfs", "destroy", f"{pinned_dataset}@" + ",".join(shorts)]


# ---- server-side execution helpers (AR-2§3.8, AR-2§3.10) -------------------------
#
# These run on the agent side; the serve() methods call them. They live here (not
# in sshd_agent) so all zfs mechanics are in one module; they raise
# ZfsValidationError on failure (the agent maps it to `_fail`) and exit via
# SystemExit / os.exec on success — they never import the agent's click/_fail (the
# agent shell owns error reporting, AR-2§3.4).


def dataset_exists(dataset: str) -> bool:
    """`zfs list -H -o name <dataset>` exits 0 (AR-2§3.3). A readiness stub-seam."""
    return subprocess.call(
        ["zfs", "list", "-H", "-o", "name", dataset],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) == 0


def parent_exists(dataset: str) -> bool:
    """The parent of `dataset` exists (`pool/a/b` -> `pool/a`; a bare `pool` -> the
    pool itself). Readiness for list/recv, whose first run CREATES the leaf via
    `zfs receive` (openzfs libzfs_sendrecv.c:4766/4832; AR-2§3.3)."""
    return dataset_exists(dataset.rsplit("/", 1)[0])


def newest_snapshot_short(pinned_dataset: str) -> str | None:
    """Short name of the `createtxg`-newest snapshot of `pinned_dataset` — the
    just-received one (single writer under the AR-2§2.9 flock, so no race). None if the
    dataset has no snapshot."""
    proc = subprocess.run(
        ["zfs", "list", "-Hp", "-o", "name", "-s", "createtxg",
         "-t", "snapshot", "-d", "1", pinned_dataset],
        capture_output=True, text=True, check=False,
    )
    snaps = [ln for ln in proc.stdout.splitlines() if "@" in ln]
    return snaps[-1].split("@", 1)[1] if snaps else None


def run_recv_and_stamp(
    recv_argv: list[str], *, pinned_dataset: str, sync_snap_prefix: str
) -> NoReturn:
    """Run `zfs receive` as an fd-inheriting subprocess, then stamp the
    just-received snapshot with the SERVER's clock (AR-2§2.7) and warn on sender clock
    drift (AR-2§2.5.1). The AR-2§3.8 carve-out: `subprocess.run` with NO stdio redirection
    inherits this process's fds (the SSH channel), so zfs reads the stream
    kernel-direct with no copy — the agent merely parks in wait(). `t0` is captured
    at receive-START so transfer time enters neither the stamp nor the comparison.
    A stamp failure is a logged WARNING, never a receive failure (an unstamped
    snapshot is kept by select_for_retention, AR-2§2.7). Exits via SystemExit."""
    t0 = int(time.time())                      # receive-START (pre-transfer)
    rc = subprocess.run(recv_argv).returncode  # inherits stdin/stdout/stderr
    if rc != 0:
        raise SystemExit(rc)
    short = newest_snapshot_short(pinned_dataset)
    if short is not None:
        name_epoch = parse_sync_snap_epoch(short, prefix=sync_snap_prefix)
        if name_epoch is not None and abs(name_epoch - t0) > _CLOCK_DRIFT_WARN_S:
            print(
                f"clan-destiny-backups: WARNING: snapshot {short!r} name time and "
                f"receiver clock differ by {abs(name_epoch - t0)}s — check NTP on "
                f"the sender", file=sys.stderr,
            )
        if subprocess.call(
            received_at_set_argv(pinned_dataset, short, t0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) != 0:
            print(
                f"clan-destiny-backups: WARNING: could not stamp received_at on "
                f"{short!r} (backup OK; retention will keep it)", file=sys.stderr,
            )
    raise SystemExit(0)


def run_retention(
    pinned_dataset: str,
    *,
    policy: config.ZfsRetention | None,
    name_prefix: str,
) -> NoReturn:
    """The retention prune (AR-2§2.7, AR-2§3.8 carve-out): list, select the GFS prune set
    server-side, destroy. Reads no clock at prune time (count-based; buckets on each
    snapshot's stored `received_at`). `name_prefix` comes from config
    (`cfg.zfs.sync_snap_prefix`, AR-2§4), so the scope is operator-configurable. A None
    policy keeps everything (no-op). Raises ZfsValidationError on a destroy error
    (the agent maps to `_fail`); exits via SystemExit otherwise."""
    if policy is None:
        raise SystemExit(0)
    listed = subprocess.run(
        list_argv(pinned_dataset), capture_output=True, text=True, check=False,
    )
    inv = DatasetInventory.from_zfs_list(
        listed.stdout, pinned_dataset=pinned_dataset
    )
    evicted = select_for_retention(
        inv.snapshots,
        keep_last=policy.keep_last,
        keep_daily=policy.keep_daily,
        keep_weekly=policy.keep_weekly,
        keep_monthly=policy.keep_monthly,
        keep_yearly=policy.keep_yearly,
        name_prefix=name_prefix,
    )
    if evicted:
        rc = subprocess.call(
            retention_destroy_argv(pinned_dataset, [s.short for s in evicted])
        )
        if rc != 0:
            raise ZfsValidationError("retention prune failed")
    raise SystemExit(0)
