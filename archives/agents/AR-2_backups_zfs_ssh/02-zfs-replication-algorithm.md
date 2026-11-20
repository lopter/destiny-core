<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §2 `ZfsBackupJob`: the replication algorithm

Normative skeletons: `skeleton/job_ssh.py` (`ZfsBackupJob`), `skeleton/zfs.py`
(the client-side snapshot model, request builders, and the server-side argv
builder shared with §3). This is the port of syncoid's replication core
(`syncoid:374-923`, sanoid `d39b51a`) onto the locked-down transport. Where
syncoid runs arbitrary `zfs` over an open SSH connection, we run exactly three
validated ops (§3); where syncoid builds shell-string pipelines with fragile
double-escaping (`syncoid:2214`, `escapeshellparam`), we build argv lists and
pipe with `subprocess` (the porting note flagged in the syncoid exploration).

## 2.1 Snapshot identity and the local inventory

A ZFS snapshot has a pool-unique **GUID** preserved across `send`/`receive`: the
received copy carries the same GUID as its source (openzfs `a3073e5b0`; the
on-wire `DRR_BEGIN` record carries `drr_toguid`/`drr_fromguid`,
`include/sys/zfs_ioctl.h`). GUID equality — not name equality — is how the two
ends agree on a common snapshot (syncoid's `getmatchingsnapshot` matches on GUID,
`syncoid:1817`).

`zfs.py` provides the inventory primitive, used for the client's own dataset and
(via the `list` op, §3) for the server's. Because `receive_resume_token` is a
property of the **filesystem/volume**, never of a snapshot (openzfs
`module/zcommon/zfs_prop.c:619-622`), the listing must include the dataset's own
row — it queries `-t filesystem,snapshot`, not `-t snapshot`:

```python
def list_argv(pinned_dataset: str) -> list[str]:
    # zfs list -Hp -d 1 -t filesystem,snapshot
    #   -o name,guid,createtxg,creation,net.clan-destiny.backups:received_at,receive_resume_token
    #   <pinned_dataset>

def parse_inventory(stdout: str, *, pinned_dataset: str) -> DatasetInventory: ...
```

`parse_inventory` returns a `DatasetInventory(snapshots: list[Snapshot],
resume_token: str | None)`: the row whose name equals `pinned_dataset` is the
filesystem row, and its `receive_resume_token` column carries the token (the
literal `-`/empty means none, §2.6); rows named `<pinned>@<short>` are the
snapshots. A `Snapshot` is a frozen dataclass `(name, short, guid, createtxg,
creation, received_at)`; `short` is the part after `@`. Parse with `-H`
(tab-separated, no header) and `-p` (exact/parsable values) and split on `\t`
(openzfs `zfs-list.8`; the `-H -p -o` scripting contract).

`createtxg` is **receiver-assigned and monotonic** (openzfs `dsl_dataset.c:1758`):
it gives a total order robust to equal `creation` timestamps (syncoid sorts by it,
`sortsnapshots` `syncoid:1611`) and is unspoofable by the sender, so it — not
`creation` — anchors both the incremental-base choice (§2.3) and the
retention iteration/kept-base (§2.7). `creation` is **sender-authored** and
preserved verbatim across receive (`dmu_recv.c:3737`), hence forgeable and used
only for diagnostics, **never** for retention. **`received_at`** is the
`net.clan-destiny.backups:received_at` user property the **receiver** stamps with its
own clock right after each receive (§2.5.1, §2.7) — the unforgeable per-snapshot
time GFS retention buckets on. The tool sets it **only on snapshots, never the
dataset**, so the listed value is the snapshot's own local stamp (user properties
are "always inherited", `zfsprops.7`, so a dataset-level value would shadow
snapshots — we never create one); the literal `-`/empty means unstamped → kept
(fail-safe, §2.7). The resume token comes from this same single call, so the server
inventory needs only one round trip (§3.3). An absent dataset (first run) lists
nothing → an empty `DatasetInventory` → the full-send bootstrap (§2.3, §3.3).

## 2.2 The sync snapshot

By default a dump fixes a fresh, consistent send point by creating a **sync
snapshot** named:

```
<sync_snap_prefix><fqdn>:<YYYYMMDDThhmmssZ>
```

— three `:`-separated fields. `<sync_snap_prefix>` is the global
`cfg.zfs.sync_snap_prefix` (default `clan-destiny-backups:`, ending in the `:`
delimiter, §4.6); `<fqdn>` is `config.fqdn` (the creating host); and the timestamp
is an **ISO-8601 basic UTC** stamp — `T` separates date and time, the trailing `Z`
anchors UTC, and it contains no `:`/`-`/`_`, so the whole name is exactly three
`:`-fields (the fqdn carries no `:` either). Recovering the timestamp is a single
`short.rsplit(":", 1)[-1]`; recognising the tool's own snapshots is
`short.startswith(cfg.zfs.sync_snap_prefix)`.

**The timestamp MUST be generated in UTC**:
`datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")`. Never
`datetime.now()` (naive local time) or `datetime.utcnow()` (naive, deprecated in
3.12+) — the `Z` in the name asserts UTC and the format must honour it. (This is the
one wall-clock read on the client's create path; every other timestamp in the tool
is already explicit-UTC or epoch, §2.7.)

This mirrors syncoid's `syncoid_<identifier>_<host>_<stamp>` (`newsyncsnap`,
`syncoid:1830-1852`) and exists for the same reason: replicate *current* data, not
whenever some external snapshotter last ran. The prefix is load-bearing — it is how
the client recognises and prunes its own old sync snapshots (§2.5.1) without
touching snapshots owned by `sanoid` or anyone else, and it scopes the agent's
retention prune (§2.7). It is configurable but **global** (fleet-wide), so every
host agrees on what "the tool's own snapshots" means.

A sync snapshot is created **only on a host the client controls directly**:
- dump-push: the client is the live source, so it creates the sync snapshot
  locally with `zfs snapshot <dataset>@<syncname>` — a plain local command, no
  RPC (§2.5.1).
- dump-pull: the live source is the *server*, and the agent has no snapshot-
  creation op (README §0.4 decision 3). dump-pull therefore replicates the
  server's latest *existing* snapshot (§2.5.2). This is the one deliberate
  asymmetry; §2.5.2 justifies it.

Restore never creates a snapshot: it replays an existing one from the backup
side (§2.5.3).

## 2.3 Strategy selection (full vs incremental vs resume)

Given the source inventory `S` and the destination inventory `D` (each obtained
locally or via the `list` op depending on which end is which, §2.5), the client
decides, entirely on its own side:

1. **Resume?** `D`'s `receive_resume_token` lives on the dataset row of the
   inventory (§2.1/§2.6), not on a snapshot. If present, resume the interrupted
   transfer first: ask the source for `zfs send -t <token>` (no other send flags,
   §2.6), receive it, then re-evaluate from step 2 with refreshed inventories. The
   in-flight sync snapshot is preserved across runs because the local source prune
   (§2.5.1) and the backup retention (§2.7) both run only on *success* and always
   keep the newest snapshot, so the token's source snapshot is still present.
   (syncoid checks the token before anything else, `syncoid:430-439`,
   `getreceivetoken` `syncoid:2228`.)
2. **Incremental?** Find the **most-recent-common snapshot**: iterate `S` newest-
   first (by `createtxg`) and pick the first whose GUID also appears in `D`. If
   found, the transfer is incremental from that snapshot to the chosen target
   snapshot (`zfs send -i <common> <dataset>@<target>`; syncoid uses `-I` to
   carry intermediates, but v1 uses `-i` for a single hop — see §2.3.1).
3. **Full?** If `D` is empty (or the dataset does not yet exist — the first-run
   bootstrap, §3.3), the transfer is a full send of the target snapshot
   (`zfs send <dataset>@<target>`); `zfs receive -s -u` creates the destination
   dataset (openzfs `libzfs_sendrecv.c:4766/4832`). The receive carries **no
   `-F`**: a full stream onto an already-existing, non-empty dataset fails closed
   (`libzfs_sendrecv.c:4781-4788`) rather than overwriting — which is the refuse
   case (step 4), not a destroy.
4. **Refuse** rather than destroy. If `D` exists, is non-empty, and shares no
   common GUID with `S` (genuinely divergent histories, not merely empty), the
   client logs a failure and the receive — being append-only (no `-F`, §3.6) —
   cannot roll the destination back. syncoid's equivalent is its "Cowardly
   refusing to destroy your existing target" guard (`syncoid:629-650`); here the
   agent structurally cannot destroy history, so the job simply reports the
   divergence. Recovery is an operator action.

   Divergence is rare by construction: the agent receives the backup dataset
   `readonly=on`/`canmount=noauto` (§3.6) so nothing writes it through POSIX,
   retention always keeps the `createtxg`-newest base (§2.7) so the common
   snapshot is never pruned out from under the next run, and a config-time
   uniqueness check forbids two jobs sharing a backup dataset (§4.4). What remains
   is genuinely out-of-band: the **source** dataset destroyed and recreated (its
   GUIDs reset, so no snapshot matches the backup) or a manual `zfs` operation on
   the backup — both of which require operator reconciliation (start a fresh
   backup dataset, or reconcile by hand), since the tool will not `-F`-overwrite
   to "fix" it.

**Strategy logging (normative).** `_run_transfer` emits **exactly one** line per
transfer naming the chosen strategy — literally `strategy=full`,
`strategy=incremental`, or `strategy=resume` — to the run log **and** to stderr,
before the data moves. The tokens are fixed and matchable so the status email and
the VM resume test (§7.4.3) can assert *how* a transfer happened, not merely that it
did: "resumed, not restarted" is proven by `strategy=resume`, never inferred from
byte counts. A restore emits the same line for its chosen strategy.

### 2.3.1 Single-hop incrementals only (v1)

v1 sends a single incremental hop (`-i`), from the most-recent-common snapshot to
the one target snapshot, not the full intermediate chain (`-I`). Rationale: the
backup target only needs to *reach* the latest state, and a single `-i` is the
simplest thing the validator must reason about (§3.6). The cost — intermediate
snapshots between the common base and the target are not replicated — is
acceptable for a backup (we want the latest data, not every interim point) and is
exactly what `--no-stream` does in syncoid (`syncoid:763`). Multi-hop `-I` is a
future enhancement, explicitly out of scope.

## 2.4 The client pipeline

The transfer is one `subprocess` pipeline with the server end reached through the
`SshChannel.popen` of the relevant op (§1.4). No shell strings: build argv lists
and connect them with `subprocess.Popen` pipes. The two shapes, by who sends:

**Client is the sender** (dump-push — `not server_is_sender`; restore-pull is
unsupported, §2.5.3):

```
zfs send -c -L [-w] [-i @<common>] <dataset>@<target>   # local, client side
  │  [→ mbuffer -q -m <size>]                           # OPTIONAL, client-local only
  └→ SshChannel.popen(<recv marker>, stdin=<pipe>)      # server execs `zfs receive -s -u` (append-only)
```

**Server is the sender** (dump-pull, restore-push — `server_is_sender`):

```
SshChannel.popen(<send marker>, stdout=<pipe>)         # server execs `zfs send`
  │  [→ mbuffer -q -m <size>]                           # OPTIONAL, client-local only
  └→ zfs receive …                                      # local: dump-pull => -s -u -o readonly=on -o canmount=noauto ; restore-push => -s -F
```

The server-side receive is **always** `zfs receive -s -u -o readonly=on -o
canmount=noauto` — append-only, no `-F`, and the backup dataset hardened read-only
(§3.6). The **client-local** receive mirrors this *by cell*: a dump-pull's local
receive writes a *backup* dataset, so it is the same `-s -u -o readonly=on -o
canmount=noauto`; a restore-push's local receive writes the client's own **live**
dataset, so it is `-s -F` (overwrite divergence, no read-only override). The
read-only hardening tracks "is this a backup dataset", which for a receive means
"is this a dump".

`zfs send` always carries `-c -L`. `-c` is the compressed stream: sends
already-compressed blocks where the dataset is compressed, a near-noop otherwise;
intrinsic to the stream, needs no decompressor on the far side. `-L`
(`--large-block`) keeps records larger than 128 KiB intact: without it, a dataset
whose `recordsize` has ever exceeded 128 KiB (the `large_blocks` feature active)
has those records **decompressed and split** into ≤128 KiB WRITE records before
sending — silently defeating `-c` on exactly the wide-record datasets (openzfs
`dmu_send.c:1603-1611` gates compressed-ARC reads on `!split_large_blocks`;
`zfs-send.8:213-219`). `-L` is a no-op when `recordsize` never exceeded 128 KiB
and redundant under `-w` (raw send implies large-block, `dmu_send.c:1969`), so it
is passed unconditionally. The stream then carries `-w` (raw) iff the
job's `zfs_raw_send` is set (§4.3). Raw send streams ciphertext, so the backup
server stores encrypted blocks and never needs the dataset key — a direct
reinforcement of the trust model (no host holds more than it needs); the
constraint is that raw incrementals must chain from a raw source (openzfs
`zfs-send.8`; `-w` implies compress+embed+largeblock, set together at
`zfs_main.c` in the `zfs send` getopt handling).

**Bandwidth note.** `-c` only reduces on-wire bytes for datasets whose blocks are
*already compressed on disk* (openzfs `zfs-send.8`); a `compression=off` dataset
streams uncompressed. Because the SSH transport sets `Compression=no` (§1.4) and
no external compressor may run server-side through the forced command (§2.4.1),
end-to-end compression is impossible unless the source dataset has ZFS
compression enabled. For bandwidth-constrained links, ensure the backed-up
datasets use `compression=on` (or a stronger algorithm); otherwise the transfer
is uncompressed.

### 2.4.1 No external compression or buffering through the forced command

The server end runs *exactly* `zfs send` or `zfs receive` — the single program
the agent execs (§3.8). It does **not** wrap them in `mbuffer`, `zstd`, or `pv`
the way syncoid does (`buildsynccmd`, `syncoid:1660-1754`), because the forced
command can exec only one program and inserting a server-side pipe element would
mean either expanding the validated surface or breaking exec-not-subprocess
(README §0.4 decision 7). `zfs send -c` makes external compression unnecessary.
`mbuffer` MAY appear as a **client-local** pipe element (it smooths bursty
`zfs send`/`receive` throughput, syncoid's main use), but it is outside the
security boundary and never crosses the SSH channel as a server command. v1 may
omit `mbuffer` entirely; if included, it is `mbuffer -q -m <mbuffer_size>` with a
fixed default, client-side only.

## 2.5 The matrix, cell by cell

`server_is_sender(action)` is the `AR-1§3.5` matrix (`rsync.server_has_sender`,
`rsync.py:27-36`), reused unchanged: it is true for `(dump, pull)` and
`(restore, push)`. ZFS realises the same data-flow column; only the per-cell
mechanics differ. **Three of the four cells are served; restore-pull is
unsupported** (§2.5.3, §3.6).

### 2.5.1 dump × push — client is the live source (server receives)

The most common cell (a fleet host pushing to the backup server). Snapshot
creation and source pruning are local; backup retention is delegated to the
server via the `retention` op:

1. `zfs snapshot <local_dataset>@<sync_snap_prefix><fqdn>:<YYYYMMDDThhmmssZ>`
   (local; the timestamp generated in UTC, §2.2).
2. `list` op → server inventory of `remote_dataset` (the backup copy). An absent
   dataset (first run) parses to an empty inventory → full send (§2.3, §3.3).
3. Pick the most-recent-common snapshot by GUID against the local inventory
   (§2.3).
4. `zfs send -c -L [-w] [-i @<common>] <local_dataset>@<syncsnap>` piped to the
   `recv` op (server runs `zfs receive -s -u <remote_dataset>` — append-only, no
   `-F`). On success the **server stamps the just-received snapshot** with its own
   clock — `zfs set net.clan-destiny.backups:received_at=<t0>` where `t0` is the
   receiver's time captured at receive-*start* — and warns if the snapshot's name
   timestamp diverges from `t0` (an inter-host clock-drift signal, §2.7). This is
   why `recv` runs as a subprocess rather than an exec (§3.8): the agent must
   survive the receive to stamp it. The stamp is the per-snapshot time GFS
   retention buckets on (§2.7); a failed stamp is a warning, not a job failure.
5. On success, **prune old local source sync snapshots**: destroy snapshots
   matching `clan-destiny-backups:*` on `<local_dataset>` except the one just sent
   (it is the next incremental base) — local `zfs destroy`; syncoid's
   `pruneoldsyncsnaps`, `syncoid:1756`. Local-only, prefix-scoped; never touches
   non-sync snapshots.
6. On success, **apply backup retention**: issue the parameterless `retention` op
   (§2.7); the server computes the GFS prune set for `<remote_dataset>` from the
   job's `zfs_retention` policy (§4.3.1) and the `createtxg`-newest-kept rule, and
   prunes the sync snapshots the GFS policy thins out. The client names no snapshot
   to delete, and the policy is count-based, so the server reads no wall clock.

### 2.5.2 dump × pull — server is the live source (server sends)

The client pulls the server's data into a local backup. Because the agent has no
snapshot-creation op (§3.3), the client replicates the server's **latest
existing** snapshot rather than creating a fresh one:

1. `list` op → server inventory of `remote_dataset`. Choose the newest snapshot
   by `createtxg` as the target. (If the server has *no* snapshot, the job fails
   with a clear message: a pull dump needs the server to be snapshotting its own
   data.)
2. List local inventory of `local_dataset` (the backup copy); pick the most-
   recent-common snapshot by GUID (§2.3).
3. `send` op (server runs `zfs send -c -L [-w] [-i @<common>] <remote_dataset>@<newest>`)
   piped to local `zfs receive -s -u <local_dataset>` (append-only, no `-F`). On
   success the **client stamps the just-received snapshot** with its *own* clock
   (`received_at`), symmetric to the server's stamp on dump-push (§2.5.1, §2.7) — so
   the dump-pull backup's GFS also buckets on a receiver-trusted time, never the
   server's sender-authored `creation`.
4. On success, **apply backup retention locally**: the client owns the local
   backup dataset, so `ZfsBackupJob` prunes it directly (no agent op) — same GFS
   policy as §2.7 (`zfs_retention`, count-based, keep `createtxg`-newest). The
   dump-pull backup holds replicas of the server's snapshots (no tool prefix), so
   the local prune is unscoped by prefix (it manages the dedicated dataset's whole
   snapshot set, §2.7).

**Why latest-existing and not fresh** (the one deliberate asymmetry, README §0.4
decision 3): granting the agent a snapshot-**creation** op would let any
backups-AppRole holder make the server mint new state on a pinned dataset.
Keeping the agent to read / stream-send / append-only-receive (plus the bounded,
config-windowed `retention` prune, §2.7) means a compromised client can never make
the server create a snapshot, and can never destroy anything beyond the
already-configured retention policy. The cost is that dump-pull's currency is the
server's own snapshot cadence — a non-issue on this fleet, where every host runs
its own periodic snapshotting (`sanoid`/equivalent).

### 2.5.3 restore × push — replay an existing backup snapshot (restore-pull is unsupported)

Restore reverses the data flow and never creates a snapshot; it replays an
existing snapshot from the *backup* side into the *live* side, with `-F` on the
receiver to discard any divergence. Only **restore × push** is supported:

- **restore × push** (server sends): the backup lives on the server
  (`remote_dataset`, the cell-2.5.1 target). The client picks a snapshot to
  restore (default: the server's newest, from a `list` op), the `send` op streams
  `zfs send -c -L [-w] [-i @<common>] <remote_dataset>@<chosen>`, and the client
  receives into its own `local_dataset` with `zfs receive -s -F` — a
  **client-local** receive, off the agent. `-F` is necessary here (the live
  dataset may have diverged) and is the client overwriting *its own* data.

- **restore × pull is unsupported** (README §0.4 decision 9). It would require the server
  to `zfs receive -F` into its *live* dataset on a client's request — letting a
  compromised backup-store host force-overwrite a peer's production data. The
  agent therefore refuses `recv` for `action == "restore"` (§3.6), the client
  refuses restore on a pull job (§2.8), and config/Nix warn on any zfs pull job
  (§4.4, §5.2). A pull job backs up but must be restored out-of-band by an
  operator.

## 2.6 Resume

`recv` always uses `zfs receive -s` (resumable): an interrupted receive leaves a
`receive_resume_token` property **on the partially-received dataset** — the
filesystem/volume, never a snapshot (openzfs `module/zcommon/zfs_prop.c:619-622`;
the token is an nvlist-packed blob of `toguid`/`fromguid`/`object`/`offset`/
`bytes`). This is why the inventory `list` op queries `-t filesystem,snapshot`
and reads the token from the **dataset row** (§2.1): a `-t snapshot`-only listing
would show `-` for every row and resume would silently never trigger. On the next
run:

- If the **server** is the receiver (dump-push), the token is read from the
  `list` op's dataset row (§2.1, §3.3) and fed back to the source's `send` as a
  local `zfs send -t <token>` (the source is the client).
- If the **client** is the receiver (dump-pull), the token is read locally — also
  from the dataset row, via `zfs get -H -o value receive_resume_token
  <local_dataset>` or the same `parse_inventory` path — and fed to the `send` op
  as a `resume_token` field (§3.4), which the agent turns into `zfs send -t
  <token>` on the server.

**The server re-pins a client-supplied token (§3.6).** `zfs send -t <token>`
derives its source dataset/snapshot from *inside* the token's nvlist, not from the
argv — and the token is not cryptographically authenticated. So for the
server-sends resume case the agent does **not** trust the token's embedded name: it
runs a dry-run (`zfs send -nvP -t <token>`) and asserts the snapshot it would send
is of the job's pinned dataset (`assert_resume_token_targets`, §3.6) before exec'ing
the real send. This keeps the §3.5 pinning guarantee on the one op whose dataset is
not on the command line. (The dump-push resume runs the `zfs send -t` *locally* on
the client against the client's own source — no agent involvement, no re-pin
needed.)

A resume `send -t` carries **only** the token — no `-c`/`-w`/`-i`/target: the
compressed/raw/largeblock/embed flags are already encoded in the token (openzfs
`libzfs_sendrecv.c:1810-1826`; syncoid filters them out for resume sends,
`syncoid:1108-1110`). A stale token (the source snapshot it references is gone)
makes `zfs send -t` fail; the client then aborts the partial state with a local
`zfs receive -A` (client-receive case) or via a `recv` op carrying `abort=true` →
`zfs receive -A <remote_dataset>` (server-receive case), and retries a clean full
or incremental (syncoid's `resetreceivestate`, `syncoid:2303`). `-A` is the one
receive-side state reset the agent permits; it is bounded to the pinned dataset
and destroys only the *partial in-flight* receive state, never a completed
snapshot (§3.7).

**Resume-currency caveat (dump-pull).** For dump-**push** the token's source
snapshot is on the *client's* local source, which the tool prunes only on success
and always keeps the newest of (§2.5.1 step 5), so an interrupted run's source
survives to the next. For dump-**pull** the token references the *server's* source
snapshot, whose lifetime is governed by the **server's own snapshotter**
(`sanoid`/equivalent) — outside this tool's control. So a dump-pull resume can be
forced into a full resend if the server prunes the in-flight source snapshot
between runs; the tool cannot prevent this without a snapshot-hold capability it
deliberately does not grant the client (§0.4 decision 3). This is an availability
limitation (extra bandwidth), not a correctness or security one. Document it; size
the server's retention to outlast a worst-case interrupted pull.

## 2.7 Retention is tool-owned, in-band, and GFS

The backup accumulates one snapshot per successful dump; `ZfsBackupJob` prunes it
**in-band**, as the final step of a *successful* dump (a failed dump never prunes
— so history is preserved while backups are broken). Retention follows a
**Grandfather-Father-Son (GFS)** policy — a count of recent / daily / weekly /
monthly / yearly snapshots to keep (`ZfsRetention`, §4.3.1) — the model restic
implements and which `select_for_retention` (`skeleton/zfs.py`) ports from restic's
`ApplyPolicy` (`~/src/golang/restic/internal/data/snapshot_policy.go:189-310`):
sort newest-first, and for each bucket with budget keep one snapshot per calendar
period transition. Retention is always performed by whichever host **owns the
backup copy**, never negotiated:

- **dump-push**: the server owns the backup dataset. The client issues the
  parameterless `retention` op (§3.3); the agent reads the GFS policy from *its
  own* copy of config, computes the prune set server-side, and prunes. The client
  never names a snapshot to delete and cannot influence the policy.
- **dump-pull**: the client owns the local backup dataset and prunes it directly
  (no agent op).

Both compute the prune set with the same `select_for_retention`. The safety
properties make this destroy capability safe to expose even to a compromised
client:

- **Count-based — no clock at prune time.** GFS keeps *N per period*, not
  *everything within a duration*: there is no duration string to parse on either
  end, and the prune reads no clock — a snapshot's period is computed from its own
  stored timestamp, so two prunes over the same set select the same evictions
  regardless of when they run.
- **Calendar period from the server-stamped `received_at` (the forge fix).** GFS
  is inherently calendar-based — it needs a per-snapshot time to bucket by — and the
  obvious candidate, `creation`, is **sender-authored and forgeable** (openzfs
  `dmu_recv.c:3737`). Bucketing on `creation` is therefore a data-loss hole: a
  compromised dump-push client can forge each pushed snapshot's `creation` into a
  distinct calendar period, consume *every* bucket's keep budget, and make the agent
  prune **all** honest pre-compromise history (the always-kept base then being the
  attacker's own newest push — preserving it is meaningless). So retention does
  **not** bucket on `creation`. Instead the **receiving side stamps each snapshot
  with its own clock** at receive — `received_at` (§2.5.1) — and GFS buckets on
  that. The receiver's clock is **unforgeable by the sending party**, so a
  compromised client can only ever land a snapshot in the period it was *actually
  pushed in* (≈ now), never a fabricated past or future one; honest history older
  than the compromise is untouchable. The stamp is captured at receive-**start**, so
  a multi-hour transfer buckets at the run's start, not its end. An unstamped
  snapshot (a stamp that failed) is **always kept** (fail-safe) and never evicted.
- **Order and the kept base use `createtxg` (unspoofable).** `createtxg` is
  receiver-assigned and pool-monotonic (openzfs `dsl_dataset.c:1758`); iteration is
  by *received* order and the always-kept snapshot is the `createtxg`-newest — the
  next incremental base, which can never be pruned, so a long chain keeps converging.
- **Scope.** On **dump-push** the agent prune is prefix-scoped to
  `clan-destiny-backups:*` (server-side safety: it never destroys a snapshot the
  tool did not create, even if the server points another snapshotter at the backup
  dataset by misconfiguration). On **dump-pull** the backup dataset is a dedicated
  local copy of the server's snapshots (which carry no tool prefix), so the client
  prune covers the dataset's whole snapshot set (`name_prefix=None`); an operator
  must not point a second snapshotter at a dump-pull backup dataset.

Because `retention` lists, selects, then destroys — and moves no data stream — it
runs as ordinary subprocesses on the server, the one exception to the
exec-not-subprocess rule (§3.8).

**A prune failure never fails the dump.** Retention runs only after the data is
already safely backed up, so a failed prune — a held snapshot, a clone, a transient
`zfs destroy` error, or a non-zero `retention` op — must **not** flip the job to
FAILED: that would raise a false alarm about a backup that in fact succeeded. The
server `retention` op exits non-zero on a destroy error, and the local-prune path
returns a non-zero `zfs destroy`, but `ZfsBackupJob` treats either as a **warning**
appended to the run log and leaves `BackupResult.return_code` at the transfer's own
result (it does not touch it in the retention step). A persistently failing prune
therefore surfaces in the status email — distinct from a backup failure — so an
operator can clear the obstruction (e.g. an unexpected hold) by hand.

## 2.8 `ZfsBackupJob` surface

`ZfsBackupJob(SshBackupJob)` implements the `BackupJob` extension points:

- `_dump(self, local_path)` / `_restore(self, local_path)` → `_replicate(action,
  …)`, which drives §2.3–§2.7 using a single `SshChannel` (opened for the job's
  duration) and one minted cert (§1.5). `_replicate` first **refuses restore on a
  pull job** ("restore is not supported for zfs pull jobs", §2.5.3) before doing
  anything else. `local_path` here is the local **dataset name** (§4.2); the
  pre-hook stdout override path (`AR-1§2.5.1`, `job.py:160-190`)
  is **rejected for zfs jobs** — a hook cannot redirect a `zfs send` to a
  different dataset (the containment logic is path-based and meaningless for a
  dataset). State this in `_replicate`: if a pre-hook returns a non-empty path,
  fail the job with "pre-hook path override is not supported for zfs jobs". (Hooks
  themselves still run — a pre-dump hook may, e.g., quiesce an application — they
  just cannot change the replicated dataset.)
- `subject(self, status)` → mirrors the rsync subject line shape
  (`job.py:391-396`), with `self.type.value == "zfs"`.
- `render_interactive_scripts(...)` → renders a `dump.sh`/`restore.sh` pair that
  reproduces the §2.4 pipeline for hand-running one job (parallel to
  `RsyncBackupJob._render_one_script`, `job.py:398-469`), minting the cert via
  the existing `interactive-issue-cert` helper (`interactive.py:70-111`) and
  opening its own ControlMaster. This is developer convenience; keep it but it is
  not on the security-critical path (the production path is `_replicate`).

The mount/readiness preflight differs from rsync/restic: a zfs job's
`local_path` is a dataset, so the orchestrator's filesystem health check
(`utils.check_path_health`, which runs `os.path.exists` + `findmnt`) would report
`MISSING` for every zfs job. The orchestrator currently runs that health check on
the `job_cfg` *before* constructing the `BackupJob` (`orchestrator.py:55-74`); for
zfs it must instead **dispatch on `job.type` before the preflight** and route zfs
to `ZfsBackupJob.local_dataset_ready()` ("the local dataset exists",
`zfs list -H -o name <local_dataset>` exits 0) rather than to the path health
check. This is a real restructuring of `orchestrator.run`, not a drop-in: the
readiness branch must learn the job type. The rsync/restic **dispatch** is
unchanged — they still route to `utils.check_path_health`. The path-health
*primitive* it calls is no longer fstab-only, however: because an rsync
endpoint's filesystem may itself be a ZFS dataset (the *job* is rsync but the
`local_path`/`remote_path` lives on a dataset, §3.3), `utils.is_mounted`
enumerates ZFS dataset mountpoints alongside fstab when the `zfs` CLI is present
and degrades to fstab-only when it is not (§3.3, §5.4). That refinement is
internal to `is_mounted`; the orchestrator's rsync/restic branch and its
`os.path.exists`-then-mount tri-state are otherwise untouched.

## 2.9 Orchestration hardening (isolation, timeout, locking)

The orchestrator runs a host's selected jobs sequentially (`orchestrator.run`,
shuffled at `6464929`). Three properties keep one job from disabling the rest, and
keep a slow or hostile peer from hanging a host's backups indefinitely:

- **Per-job isolation.** Wrap each job body in `try/except Exception` so an
  unhandled error (a failed `SshChannel` master open, a slow/unreachable OpenBao
  cert mint, any exception in `_replicate`) becomes a per-job FAILED status email
  and a `continue` to the next job — mirroring the existing not-mounted `continue`
  — instead of propagating out of `run()` and aborting every remaining job.
- **Per-job wall-clock timeout.** A watchdog `threading.Timer` (off the main
  thread, so the orchestrator is not pinned to it and the bound can nest) limits
  each job's total runtime — sized to the longest expected transfer, and
  spanning job *construction* too so a black-holed OpenBao cert mint is bounded
  as well. On expiry it kills the job's subprocess *tree*, not just the top
  child: every transfer subprocess is spawned as a process-group leader
  (`start_new_session=True`) and registered with a per-job `Aborter`, which
  SIGTERMs each group and, after a short grace, SIGKILLs it — collapsing a whole
  `rsync`→`ssh` or `zfs send`→`ssh receive` pipeline instead of orphaning the
  forked `ssh`. The main thread, blocked in an `Aborter`-mediated wait on a
  now-dead child, re-raises a `JobTimeout` that the per-job isolation above
  turns into a single FAILED email — so a timed-out job is never miscounted as
  an ordinary transfer failure. The abort is complete when the `Aborter` has
  sent its last signal. An `Aborter` call re-raises `JobTimeout` only when the
  abort is complete (`Aborter.spawn` and `Aborter._reap`, `abort.py`), and the
  watchdog joins its Timer thread before it exits (`_wall_clock_timeout`,
  `orchestrator.py`). Thus the job unwinds, and the next job starts, after the
  grace: an unwind during the grace runs `ssh -O exit`, which closes the
  ControlMaster while the `ssh` clients still close their channels. The join
  is necessary because the Timer can fire while the main thread is outside the
  `Aborter` (for example in the OpenBao cert mint), and then no `Aborter` call
  waits for the abort. The ControlMaster is exempt: it is reaped by
  `ssh -O exit` on the normal unwind (a separate `-f` daemon, never
  group-killed). Killing is the mechanism and the Timer is only one trigger, so
  the `Aborter` stays trigger-agnostic and unit-testable without a clock. This
  bound sits below the systemd unit's `TimeoutStartSec` (§5.4, the
  whole-sequence backstop) and above the SSH-level liveness guards
  (`ConnectTimeout`/`ServerAliveInterval`/`ServerAliveCountMax`, §1.4) that
  bound a silently-dead peer.
- **Per-dataset lock.** Guard each job with a non-blocking `flock` (e.g. on
  `/run/clan-destiny-backups/<local_dataset>.lock`). systemd serialises the *unit*
  but not the *binary*, so a hand-run `clan-destiny-backups dump` could otherwise
  race the timer-launched run on the same dataset and corrupt an in-flight receive
  (§2.3 step 4). The lock is per-dataset, so independent jobs still run concurrently
  across separate invocations. **Contention is "skip", not "fail":** acquire the
  lock as an explicit orchestrator preflight step *before* entering the job's `with`
  block, and on `EWOULDBLOCK` log an "already running, skipping" line and
  `continue` — this is a **distinct** path from the per-job `try/except` (which
  turns *errors* into a FAILED status email). A held lock is not a failure and must
  not email FAILED. (Do not raise from `BackupJob.__enter__` to signal contention —
  the per-job `try/except` would misclassify it; hold the lock in the orchestrator,
  or have `__enter__` raise a dedicated `JobAlreadyRunning` the orchestrator catches
  separately from `Exception`.)

These are deliberately outside `ZfsBackupJob` (in the orchestrator and the
`BackupJob` base) so they protect the rsync and restic backends too.
