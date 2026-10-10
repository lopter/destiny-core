<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §3 The `sshd-agent` RPC surface and the ZFS op `serve` methods

This is the security core of this document. It extends `AR-1§3` (the rsync
`sshd-agent`), preserving every invariant of the `AR-1§3.3` critical path. Normative
skeletons: `skeleton/sshd_agent.py` (the dispatch), `skeleton/zfs.py` (the request
model + each op's `serve`/`_build_argv` and the server-side helpers). Baselines:
`sshd_agent/command.py`, `sshd_agent/auth_info.py`, `rsync.py` at destiny-core
`6464929`.

## 3.1 What changes conceptually

Before (rsync only): `sshd-agent` decodes a `{jobName, action}` marker from
`SSH_ORIGINAL_COMMAND`, runs the `AR-1§3.3` steps 1–6, then validates rsync's own
server argv (`AR-1§3.7`) and `os.execvp("rsync", …)` (`command.py:98-137`).

After: steps 1–3 (parse cert, pin CA, identify caller) and the request decode
are **unchanged and shared** across both job types. After identifying the caller
and the job, the agent **dispatches on `job.type`**:

- `BackupType.RSYNC` → the existing path, byte-for-byte (`command.py:117-137`):
  the job-type check at `command.py:117` stops being a hard requirement and
  becomes a branch.
- `BackupType.ZFS` → decode the structured ZFS request (§3.4) and call
  `req.serve(ctx)` — the op's own method does the op-aware readiness check (§3.3),
  builds the argv via its pure `_build_argv` (§3.6), and either `os.execvp("zfs", …)`s
  or runs the §3.8 subprocess carve-out (`retention` prune / dump-`recv` stamp).
  No `match` on the request type (§3.6, §3.10).

The authentication and identity invariants (`AR-1§3.3` steps 1–3) are **not
duplicated** per type; they run once, before the dispatch, exactly as today.
This is the single most important structural rule: a new backend may add a new
*authorisation+validation* arm, but it may never get its own copy of the
*authentication* steps — those stay centralised so the CA pin and host-key
identity can never drift between backends.

## 3.2 The marker carries the request for both types

For rsync, `SSH_ORIGINAL_COMMAND` is formed by rsync itself: the marker (carried
in `--rsync-path`) followed by rsync's `--server …` argv (`AR-1§3.6`). For ZFS,
**we** form the command — the client runs `ssh <server> <marker>` directly
(§1.4) — so `SSH_ORIGINAL_COMMAND` is *exactly* the single marker token and
nothing else. The agent therefore does not need to parse a trailing argv for ZFS;
the entire request lives inside the marker (§3.4).

This means the existing decode at `command.py:98-107` generalises cleanly: pop
the first whitespace token as the marker, base64url-decode its payload, and
branch on shape. The rsync payload is `{jobName, action}`; the ZFS payload is the
richer object of §3.4. `decode_request` (`rsync.py:48-62`) is renamed/relocated
to a shared `protocol.py` (or kept in a leaf module both `rsync.py` and `zfs.py`
import) and extended to return the full decoded object so the agent can branch on
`op`; the rsync `{jobName, action}` shape is the `op="rsync"`-implied case.
Keep the existing error string byte-for-byte: any decode/shape failure →
``"Could not decode request from `SSH_ORIGINAL_COMMAND`"`` (`command.py:101,106`,
normative per `AR-1§3.9`).

## 3.3 The op vocabulary

A `zfs` job's request names exactly one of four operations. Each maps to a
single `zfs` subcommand the agent builds and execs — **except `retention`**,
which lists/selects/destroys and so runs as subprocesses (§3.8 carve-out).
**There is no other** operation — no `snapshot`, arbitrary `destroy`, `rollback`,
`rename`, `set`, `clone`, `hold`, or `bookmark`.

| `op` | server runs | used by (§2.5) | data direction |
| --- | --- | --- | --- |
| `list` | `zfs list -Hp -d 1 -t filesystem,snapshot -o name,guid,createtxg,creation,net.clan-destiny.backups:received_at,receive_resume_token <ds>` | every cell (inventory + dataset-row resume token) | server → client (stdout text) |
| `send` | `zfs send -c -L [-w] [-i @<base>] <ds>@<snap>` *or* `zfs send -t <token>` | dump-pull, restore-push | server → client (stream) |
| `recv` | `zfs receive -s -u -o readonly=on -o canmount=noauto <ds>` *or* `zfs receive -A <ds>` | dump-push only (append-only) | client → server (stream) |
| `retention` | `zfs list …` → select server-side → `zfs destroy <ds>@s1,s2,…` | dump-push (post-success prune, §2.7) | none (control) |

`list` is read-only and must use `-t filesystem,snapshot` so the dataset row
carries `receive_resume_token` (a snapshot has no such property — openzfs
`module/zcommon/zfs_prop.c:619-622`). `send` is read-only (it never creates the
snapshot — §2.5.2). `recv` is **append-only**: `zfs receive -s -u`, never `-F`,
and served only for `action == "dump"` (restore-pull is unsupported, §2.5.3); its
writes are confined to the pinned dataset (§3.7). `retention` is the only op that
destroys completed snapshots, and only the bounded set `select_for_retention`
computes server-side (§2.7).

The agent's **readiness check** (the `AR-1§3.3` step 6 analogue) is type- *and*
op-aware. For rsync it stays the tri-state path-health check
(`_check_path_health(remote_path)`, `command.py:117-127`), which distinguishes
**missing** from **not-mounted** with two distinct normative error strings
(destiny-core `1f00caf`/`2315aae`) — it is not a single boolean, and that
distinction must survive.

The **not-mounted** leg must be ZFS-aware, because an rsync endpoint's
filesystem may itself be a ZFS dataset even though the *job* is rsync-typed: a
receiver's `remote_path` is an ordinary POSIX directory that, on a backup
server, commonly lives on a ZFS dataset mounted via its `mountpoint` property
(e.g. job `qemu_etke_cc` → `/stash/volumes/backups/qemu-etke-cc/` on a ZFS
host). Such datasets **never appear in `/etc/fstab`** — ZFS mounts them from the
dataset property, not an fstab line — so the fstab-only `utils.is_mounted`
(`utils.py:47-95` at destiny-core `93f0c2a`) is doubly wrong on them: it reports
a *mounted* dataset as not-mounted (the observed production failure: rsync
rejected with `Authorization failed: remote_path is not mounted` while `findmnt`
on the host showed it mounted) and, symmetrically, an *unmounted* dataset as
mounted (a silent leak onto the parent filesystem). The corrected `is_mounted`
therefore compares against the set of **declared mountpoints** — paths that
should host a filesystem whether or not one is mounted there *now* — built as
the union of fstab targets (`findmnt --json --fstab`) and ZFS dataset
mountpoints (`zfs list -H -o mountpoint`, paths only, skipping
`none`/`legacy`/`-`). The endpoint is mounted iff the **deepest declared
mountpoint at or above `remote_path` equals the live mount** that
`findmnt --json --target` reports backs it; a declared mountpoint sitting
*between* the path and the nearest live mount is the not-mounted case (its
filesystem is absent and writes would leak onto the parent).

ZFS enumeration is **conditional on the `zfs` CLI being present**, which ties it
directly to the `useZfs` build flag (§5.4): a `zfs`-free package — a host with
no ZFS jobs, and the §7.5 rsync regression baseline — has no `zfs` binary, so
the enumeration is skipped on `FileNotFoundError` and the check degrades to
**fstab-only**, which is correct because such a host has no ZFS mounts to
account for. A `useZfs` host has both the `zfs` binary and a loaded module, so
enumeration succeeds. Only a `zfs` that *is* present yet exits non-zero (a
genuine pool/transport fault on a ZFS host) is a **hard error** surfaced from
stderr — never silently degraded, lest a transient fault re-introduce the
not-mounted false-positive. The decision (deepest-declared vs live mount) is a
pure function fed the three enumerations, so the policy is unit-testable without
`findmnt` or a real pool (§7.3).

For zfs:
- `send`, `retention` → the pinned dataset **exists** (`zfs.dataset_exists`).
- `list`, `recv` → the pinned dataset's **parent** exists (`zfs.parent_exists`): the
  first-ever backup creates the leaf via `zfs receive` (openzfs
  `libzfs_sendrecv.c:4766/4832`). Requiring the *leaf* to exist here — as v1 did
  for all ops — would make the first backup impossible.

For `list` specifically, the absent-leaf case must be a **positive** signal, not
inferred by exclusion. The agent already knows (via `zfs.parent_exists`) that the
parent exists; if the leaf does not yet exist it **exits 0 with empty stdout**
instead of exec'ing `zfs list`. (Exec'ing it would exit *non-zero* with a "dataset
does not exist" message — indistinguishable, by exit code, from a transient
pool/transport fault or even an auth rejection, all of which are also non-zero +
empty stdout.) The client's contract is then unambiguous: **`list` exit 0 → parse
the inventory (empty ⇒ bootstrap ⇒ full send, §2.3); any non-zero exit → a hard
error, surfaced from stderr.** This stops a momentary `zfs`/transport failure from
being misread as "empty dataset, do a full resend" (wasteful on a slow link, and
it would mask the real fault). It is a tiny read-only carve-out — an existence
check, then either exec or a clean exit 0 — unrelated to the `retention`
subprocess carve-out (§3.8).

The zfs readiness probes `zfs.dataset_exists`/`zfs.parent_exists` live in `zfs.py`
(each op's `serve` calls them); they are stub-seams a unit test can patch, the same
way `_check_path_health` wraps the rsync probe (`command.py:34-38`).

## 3.4 The structured ZFS request

The ZFS marker payload is a compact base64url-wrapped JSON object. Because it is
**untrusted input decoded on the server's forced-command boundary**, it is a
pydantic **discriminated union** keyed on `op` — one model per operation — rather
than a single flat model. The marker wrapping
(`clan-destiny-backups-request:` + base64url) lives in
`ZfsRequest.encode`/`.decode`; pydantic handles the JSON↔model half
(`skeleton/zfs.py`):

```python
class ZfsRequest(pydantic.BaseModel):            # its OWN base, NOT config.BaseModel
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True,
                              frozen=True, strict=True, extra="forbid")
    job_name: str
    action: Literal["dump", "restore"]
    def encode(self) -> str: ...                     # -> "clan-destiny-backups-request:<b64url>"
    @classmethod
    def decode(cls, marker: str) -> ZfsRequestT: ... # -> the concrete op subtype

class ZfsListRequest(ZfsRequest):      op: Literal["list"] = "list"
class ZfsRetentionRequest(ZfsRequest): op: Literal["retention"] = "retention"
class ZfsRecvRequest(ZfsRequest):      op: Literal["recv"] = "recv"; abort: bool = False
class ZfsSendRequest(ZfsRequest):
    op: Literal["send"] = "send"
    target: ShortName | None = None        # snapshot to send (None only with a token)
    base:   ShortName | None = None        # incremental source, or None for a full send
    raw:    bool = False                   # -w
    resume_token: ResumeToken | None = None

ZfsRequestT = ZfsListRequest | ZfsSendRequest | ZfsRecvRequest | ZfsRetentionRequest
_REQUEST_ADAPTER = TypeAdapter(                      # validate_json() picks the member by `op`
    Annotated[ZfsRequestT, Field(discriminator="op")])
```

Why pydantic, and why the split (this is a security improvement, not just style):

- **A separate base, not `config.BaseModel`.** The request is the *wire-protocol*
  domain; `config.BaseModel` is the *on-disk config-file* domain. Coupling them
  would let a change to the config base silently alter the SSH request format, so
  `ZfsRequest` carries its **own** `ConfigDict` — `alias_generator=to_camel`
  (jobName/resumeToken), `populate_by_name=True` (so the client can construct by
  field name), `frozen`, `strict`, and `extra="forbid"`. (It happens to look like
  `config.py:9-22`; that overlap is coincidental, not inheritance.)
- **`strict=True` + `extra="forbid"`** make the decode *stricter* than the
  hand-rolled `obj.get(...)` it replaces: a JSON number will not coerce to a
  `str`, and an unknown key is rejected rather than silently ignored.
- **The per-op split makes field-exclusion structural.** `ZfsRecvRequest` has no
  `target`/`base`/`raw`/`resume_token` field at all; `ZfsListRequest` and
  `ZfsRetentionRequest` have none of the optional fields. With `extra="forbid"`, a
  `recv` marker that smuggles a `target` key is a **decode-time rejection**, not
  something a `_build_argv` must remember to guard. The discriminator routes the
  JSON to the right model by `op` before field validation runs.
- **`ShortName`/`ResumeToken`** are `Annotated[str, AfterValidator(...)]` types,
  matched with **`re.fullmatch`** (not `re.match`, whose `$` matches before a
  trailing newline — `re.match` would accept `"snap\n"`). Short names match
  `[A-Za-z0-9][A-Za-z0-9_.:\-]*` (no `/`, `@`, `#`, whitespace, leading `-`, or
  trailing newline — so a name can never escape the pinned dataset, name a
  bookmark, add a second `@`, or smuggle a newline, §3.5). Resume tokens match the
  real token grammar `[0-9]+-[0-9a-f]+-[0-9a-f]+-[0-9a-f]+` (a ZFS token is
  `<version:dec>-<fletcher4:hex>-<nvlistlen:hex>-<payload:hex>`, openzfs
  `libzfs_sendrecv.c:1541` — *not* plain hex); this charset gate is only a cheap
  shape check, and the **authoritative** guard on a resume send is the server-side
  dataset-pin validation in §3.6. A `ZfsSendRequest` `model_validator(mode="after")`
  enforces resume-token-XOR-`target`/`base`.
- **`decode` raises `ValueError`** on any problem (it wraps pydantic's
  `ValidationError`), so the agent catches one exception type and maps it to the
  normative ``"Could not decode request from `SSH_ORIGINAL_COMMAND`"`` (§3.2),
  byte-for-byte unchanged. There is **no `rollback`/`-F` field** anywhere — the
  agent `recv` is unconditionally append-only (§3.6); `retention` is parameterless
  (§2.7).

The client never sends, and the agent never accepts, a raw `zfs` flag string. The
field surface is exactly the per-op models above; the agent owns argv construction
(§3.6). This is what makes the ZFS path *more* default-deny than the rsync path:
there is no option allowlist to get wrong because there is no caller-supplied
option list at all — and the op/field pairing is now enforced by the type system,
not by validator bookkeeping.

## 3.5 Dataset pinning

The agent resolves the job from `job_name` (the `AR-1§3.3` step-5 ownership checks
are unchanged: `from_fqdn == job.local_host`, `cfg.fqdn == job.remote_host`) and
takes the pinned dataset from **config**, never from the request:

```python
pinned = job.remote_path     # the dataset name from config, §4.2
```

Every snapshot the request names is resolved as `f"{pinned}@{short}"`. A request
can only ever reference snapshots of `pinned`. There is no code path that lets a
request name a bare dataset, a parent, a child, or a sibling: the agent always
emits exactly `pinned` (for `list`/`recv`) or `pinned@<validated-short>` (for
`send` targets/bases). This is the §3.7 containment guarantee, enforced by
construction rather than by parsing.

## 3.6 Per-op argv construction (`_build_argv`) and `serve` (default-deny by construction)

Each request class carries two methods, so there is **no free argv-builder and no
`match` on the request type** — polymorphism does the dispatch:

```python
class ZfsSendRequest(ZfsRequest):
    def _build_argv(self, ctx: ServeContext) -> list[str]: ...   # PURE, testable
    def serve(self, ctx: ServeContext) -> NoReturn: ...          # readiness+exec
```

- **`_build_argv(self, ctx)`** is the **pure** default-deny builder — the ZFS
  analogue of `rsync.validate_server_command` (`rsync.py:196-243`): direction gate +
  dataset pinning + flag closure, raising `ZfsValidationError`, returning the argv
  (no I/O). It is per-class, so each only reads the fields its model defines (the
  op/field-exclusion is already structural at decode, §3.4). Keeping it pure
  preserves the §7.1 adversarial argv table (you cannot unit-test a method that
  `os.execvp`s). `ZfsListRequest._build_argv` returns `list_argv`; `ZfsRetentionRequest`
  has no `_build_argv` (it runs subprocesses via `run_retention`).
- **`serve(self, ctx)`** is the side-effecting wrapper the agent calls: readiness +
  bootstrap + `_build_argv` + exec/subprocess (+ retention/stamp). It exits via
  `os.execvp`/`SystemExit` and raises `ZfsValidationError` on authz failure (the
  agent maps it to `_fail`; §3.10). `ServeContext` (built by the agent) carries the
  `pinned_dataset`, `server_is_sender`, `sync_snap_prefix` (§4.6), and
  `retention_policy` — so the request classes never reach into config/job
  themselves; an op's `serve` takes only the context (the §3.4 split). (`zfs.py`
  imports `config` for the `ZfsRetention` *type*; that's fine — `config` is a
  standalone schema and imports nothing back.)

The `_build_argv` rules, by request type:

**`ZfsListRequest`** — emit, verbatim, with no value taken from the request except
the (constant) pinned dataset (the model has no other fields to reject):
```
["zfs", "list", "-Hp", "-d", "1", "-t", "filesystem,snapshot",
 "-o", "name,guid,createtxg,creation,net.clan-destiny.backups:received_at,receive_resume_token",
 pinned_dataset]
```
This is exactly `zfs.list_argv(pinned_dataset)` (skeleton `zfs.py`, the
`_LIST_COLUMNS` set); the inventory parser unpacks all six columns
(`DatasetInventory.from_zfs_list`, §2.1). `-t filesystem,snapshot` is required so
the dataset row carries the resume token (§2.6); the
`net.clan-destiny.backups:received_at` column is the receiver-stamped time GFS
retention buckets on (§2.7), and `creation` is carried for diagnostics only —
retention never reads it (§2.1, §2.7). (A `list` marker that carried a send/recv
field would already have failed decode — `extra="forbid"`, §3.4 — so there is
nothing to reject here.)

**`ZfsSendRequest`** — the **direction gate**: a send is permitted **iff**
`server_is_sender` (the `AR-1§3.5` matrix, computed from `(action, direction)`).
A `send` request on a cell where the server is the *receiver* is rejected
("server is not the sender for this action/direction") — the ZFS analogue of
`AR-1§3.7` rule 2, and the boundary that stops a compromised client turning a
backup-receive into a data-exfil send. Then:
- if `resume_token` is set: `["zfs","send","-t", resume_token]` — **only** the
  token (`target`/`base`/`raw` are rejected at decode by the `ZfsSendRequest`
  validator, §3.4; the compressed/raw/embed/largeblock flags are already encoded in
  the token, openzfs `libzfs_sendrecv.c:1810-1826`; syncoid likewise strips them,
  `syncoid:1108-1110`). **This is the one op whose dataset is not on the argv** —
  `zfs send -t` derives the source dataset/snapshot from inside the (unauthenticated)
  token, so the §3.5 pin cannot be applied by construction here. The agent
  therefore re-pins it server-side **before** building/exec'ing the send: it calls
  `assert_resume_token_targets(resume_token, pinned_dataset)` (§3.10), which dry-runs
  `zfs send -nvP -t <token>` and rejects ("resume token does not reference the
  pinned dataset") unless the snapshot it would send is of `pinned_dataset`. Without
  this, a compromised client on a dump-pull/restore-push cell could forge a token
  naming any dataset on the store — the one place the §3.5 guarantee is enforced by
  validation rather than by construction.
- else: require `target`; emit `["zfs","send","-c","-L", *(["-w"] if req.raw else []),
  *(["-i", f"@{base}"] if base else []), f"{pinned_dataset}@{target}"]`.
- `-c` is present on a non-resume send; `-w` only on `req.raw`. **No** `-R` (no
  recursive / replication stream — v1 is single-dataset, README §0.4 decision 6),
  **no** `-p` property stream the client could exploit, **no** caller-supplied
  `-o`.

**`recv`** — permitted **iff** `not server_is_sender` (the mirror gate) **and**
`req.action == "dump"`. The action check bans restore-pull: the only server-
receive cell we serve is dump-push (restore-pull's recv is rejected with "server
receive is only permitted for dump", §2.5.3). Then:
- if `abort`: `["zfs","receive","-A", pinned_dataset]` (resume reset, §2.6). No
  other flags.
- else: `["zfs","receive","-s","-u","-o","readonly=on","-o","canmount=noauto",
  pinned_dataset]` — **append-only**, always. `-s` (resumable), `-u`
  (do-not-mount), and the two `-o` overrides are **fixed agent policy**, never
  from the request. `readonly=on` makes the backup dataset reject POSIX writes, so
  nothing — a stray mount, an operator — can silently diverge it from the source;
  `zfs receive` itself operates at the DSL/DMU layer, not the POSIX layer, so it
  still appends to a `readonly=on` dataset (this is the standard backup-target
  configuration). `canmount=noauto` keeps it from auto-mounting on import/boot.
  Both persist as local properties once set on the first (creating) receive;
  re-passing them on every incremental is idempotent and keeps them enforced.
  (Implementer: confirm `-o` is accepted on a *resuming* `receive -s` for the
  target zfs version; if a version rejects property overrides mid-resume, apply the
  two properties via a one-time `zfs set readonly=on canmount=noauto <ds>` after
  the first successful receive instead — the append-only security argument is
  unchanged either way.) There is **no `-F`** on the agent path: a dump may only fast-forward or create, so a
  compromised client can never roll the backup dataset back to destroy history
  (the divergent case fails closed, openzfs `libzfs_sendrecv.c:5181-5191`).
  **No** `-d`/`-e` (dataset-name remapping — would let the stream land outside
  `pinned_dataset`), **no** *caller-supplied* `-o`/`-x`, **no** `-M`/anything else.

**`retention`** — **not** built here (it is not a single exec). The agent runs it
via `run_retention` (§2.7, §3.8): list the pinned dataset, compute the prune set
server-side with `select_for_retention` (the job's GFS `zfs_retention` policy,
§4.3.1 — count-based, **no clock** — always keeping the `createtxg`-newest,
prefix-scoped to `clan-destiny-backups:*`), then `zfs destroy <pinned>@s1,s2,…`. The
request is parameterless; the client names no snapshot and cannot influence the
policy. Permitted only on dump-push (`not server_is_sender and action == "dump"`,
§3.10).

Because the builder constructs each argv from a closed template and a validated,
dataset-pinned set of fields, "default-deny" is structural: a field the builder
does not read cannot reach `zfs`, and a future ZFS flag cannot appear unless this
function is changed to emit it. There is no allowlist to be incomplete.

## 3.7 Containment and the bounded destructive surface

The §3.7 containment guarantee for ZFS (the analogue of `AR-1§3.7` rule 5):

- **Reads and sends** (`list`, `send`) can only touch snapshots of
  `pinned_dataset` (§3.5). A compromised client cannot read any other dataset.
- **Writes** (`recv`) can only land in `pinned_dataset`, **append-only**: `-d`/
  `-e` remapping is rejected (§3.6), and there is no `-F`, so a write can only
  fast-forward or create — never roll the dataset back.
- The only **destructive** effects the agent can have, and their bounds:
  - `zfs receive -A` destroys only the *in-flight partial* resumable-receive
    state on the pinned dataset (§2.6), never a completed snapshot.
  - `retention` destroys completed snapshots, but only the bounded set
    `select_for_retention` computes server-side (§2.7): prefix-scoped to
    `clan-destiny-backups:*`, never the `createtxg`-newest base, and only those the
    GFS policy thins out. The client supplies no snapshot to delete and cannot
    influence the policy (it is read from the agent's own config), and the
    selection reads no clock — so it can at most enforce the already-configured
    policy, never evict the incremental base. The forge residual (a client placing
    its *own* pushed snapshots into a chosen calendar period via a forged
    `creation`) is bounded to the tool's own sync snapshots and cannot touch the
    base (§2.7).
  - There is **no** `zfs receive -F` on the agent path, and **no** client-driven
    `zfs destroy`, `rollback`, `snapshot`, `rename`, or `set`. The agent does run
    one internal `zfs set` after a dump receive — the `received_at` stamp (§2.7) —
    but it is **not a client-facing op and not client-controllable**: the property
    name is a fixed constant, the value is the *server's own clock*, the target is
    the pinned dataset's just-received snapshot, and it is a non-destructive
    metadata write (it cannot delete or alter data). A backups-AppRole holder cannot
    make a server create a snapshot, roll a dataset back, overwrite a peer's live
    data (restore-pull is refused, §2.5.3), choose a property/value/target, or mutate
    any dataset other than by an append-only `zfs receive` (+ its fixed stamp) plus
    the two bounded destroys above.

The honest residual: a compromised client can (a) read the pinned dataset's
backup history via `list`/`send`, (b) **append** attacker-controlled new
snapshots via `recv` (post-compromise backups are garbage regardless — the client
owns the source), (c) abort an in-flight receive, and (d) trigger the configured
retention prune (idempotent, policy-bounded). It **cannot** roll back / destroy
pre-compromise history, cannot reach any other dataset, and cannot run arbitrary
commands. This matches the rsync path's residual (`AR-1§3.7` closing note: the real
boundaries are data-flow direction and path pinning) — for ZFS those are the §3.6
direction/action gates and §3.5 dataset pinning, plus the append-only-recv and
forge-resistant-retention rules above.

## 3.8 Exec, not subprocess (and the two carve-outs)

As in `AR-1§3.8`, `send`, `list`, and `receive -A` end in `os.execvp("zfs", argv)`
(replace the process) so the `zfs` stream speaks directly over the inherited SSH
stdio. `list` also execs `zfs` (its stdout is the text inventory the client
parses); the agent does not buffer or reformat it. The `zfs` binary is propagated
by the backups package (§5.4) and resolves on the sshd PATH
(`/run/current-system/sw/bin`). The exec-not-subprocess property exists to avoid
**proxying a stream through (and copying it in) a surviving Python process** — so
the carve-outs below preserve it for the right reason, not by accident.

There are **two carve-outs**, both `subprocess`:

1. **`retention`** (`run_retention`) moves **no data stream** — it lists, selects
   server-side, and `zfs destroy`s — so the exec rule does not apply; it runs
   `subprocess` calls and exits with a status.
2. **dump-push `recv`** (`run_recv_and_stamp`) *does* carry a stream, but runs
   `zfs receive` as a `subprocess.run(recv_argv)` with **no stdio redirection**, so
   the child **inherits the agent's fds — which are the SSH channel** — and reads
   the stream kernel-direct. There is **no copy**: the parent merely parks in
   `wait()`. This is what lets the agent survive the receive to stamp the
   just-received snapshot with `received_at` (the server clock, §2.7) and warn on
   sender clock drift (§2.5.1) — which `execvp` (process replaced) could not. `t0`
   is captured at receive-start, so transfer time enters neither the stamp nor the
   warning. A failed stamp is a logged warning, never a receive failure.

Every other stream-carrying op still execs.

## 3.9 Error reporting

Unchanged from `AR-1§3.9`: all protocol JSON is compact and single-line, errors go
to **stderr** prefixed `clan-destiny-backups: `, then exit 1; the success path
emits nothing and the `zfs` process owns stdio. The existing error strings are
reused verbatim where they apply (the decode error, the authn/identity errors of
`AR-1§3.3` steps 1–3, the ownership errors of step 5). New ZFS-specific strings
(the direction gate, the readiness failure, the validation failures) follow the
same `Authorization failed: <reason>` shape as `command.py:112-134` and are
listed normatively in `skeleton/sshd_agent.py`; keep them byte-for-byte so the
client can match them.

## 3.10 The dispatch, in order

The full `sshd-agent` flow, making explicit which steps are shared and which
branch (cf. `command.py:65-137`):

1. Parse the certificate (`AR-1§3.2`, `auth_info.parse`, `command.py:75-81`) —
   **shared**.
2. Pin the CA (`command.py:83-88`) — **shared**.
3. Identify the caller via `known_hosts` (`command.py:90-96`) — **shared**.
4. Pop+decode the marker (§3.2). For an rsync job the payload is `{jobName,
   action}`; for a zfs job it is the §3.4 object — but the agent does not yet
   know the type, so it decodes the common head (`jobName`, `action`) first,
   resolves the job, then re-interprets the rest per type — **shared head,
   typed tail**.
5. Ownership: job exists, `from_fqdn == job.local_host`, `cfg.fqdn ==
   job.remote_host` (`command.py:109-116`) — **shared**.
6. **Dispatch on `job.type`:**
   - `RSYNC`: readiness = the tri-state `_check_path_health(remote_path)`
     (MISSING vs NOT_MOUNTED → two distinct normative strings, `command.py:117-127`,
     destiny-core `1f00caf`/`2315aae`); validate the trailing rsync argv
     (`validate_server_command`, `AR-1§3.7`); `os.execvp("rsync", argv)`. Unchanged.
   - `ZFS`: `req = ZfsRequest.decode(marker)` → the concrete op subtype (the
     §3.4 discriminated union); **assert the head agrees with the body** —
     `req.job_name == job_name and req.action == action_value` — else the decode
     error (defense-in-depth: the head and body decode the same marker bytes and
     cannot disagree today, but the assert stops a future decoder split from
     reintroducing a direction flip). Then build the `ServeContext` and **dispatch
     polymorphically** — no `match` on the request type:
     ```python
     serve_ctx = zfs.ServeContext(   # a distinct name from the click `ctx` (§0.6, mypy)
         pinned_dataset=job.remote_path,
         server_is_sender=rsync.server_has_sender(req.action, job.direction),
         sync_snap_prefix=cfg.zfs.sync_snap_prefix,   # §4.6
         retention_policy=job.zfs_retention,          # §4.3.1
     )
     try:
         req.serve(serve_ctx)  # readiness + bootstrap + build + exec/subprocess; exits
     except zfs.ZfsValidationError as ex:
         _fail(f"Authorization failed: {ex}")
     ```
     Each op's `serve` (on its request class, §3.6) does its own readiness/bootstrap
     and either `os.execvp`s or (dump `recv`, `retention`) runs the §3.8 subprocess
     carve-out, then exits. The agent never re-implements the per-op logic: the
     resume-token re-pin (`assert_resume_token_targets`), the `list`-leaf-absent
     exit-0 bootstrap (§3.3), the retention dump-push gate + prune (§2.7), and the
     `recv` stamp (§2.7) all live in the respective `serve`. The agent only maps the
     `ZfsValidationError` they raise to `_fail` — error reporting stays in the agent
     shell (the §3.4 domain split).
   - Any other type: ``"Authorization failed: unsupported job type"``.

Steps 1–5 are the immutable critical path; step 6 is the only place a backend's
mechanics live. This keeps the property from README §0.2: every op, on every
channel, re-authenticates the caller and re-authorises the job before it acts.
