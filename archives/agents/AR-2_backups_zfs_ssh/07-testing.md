<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §7 Testing

Mirror the base spec's posture (`AR-1§7`): `pytest` + `dobles` for unit tests,
following the project's pytest/dobles guidelines
(`@destiny-core//library/python/pytest-dobles-guidelines.claude.md`), and one
NixOS VM test that exercises the security-critical path end to end against real
OpenBao, sshd, and ZFS. `dobles` auto-verifies and tears down via its pytest
plugin (no fixture needed). Baseline test layout:
`@destiny-core//library/python/backups/tests/` at destiny-core `6464929`.

## 7.1 Unit tests — the ZFS argv builders (the security-critical surface)

Each request class's `_build_argv(ctx)` (§3.6) is the analogue of
`validate_server_command`, which the base suite already covers; give them the same
adversarial treatment. They are **pure** (that is why they are kept separate from
the side-effecting `serve` — §3.6), no I/O — table-driven `pytest.mark.parametrize`,
no `dobles` needed. Build a `ServeContext` per case and call
`req._build_argv(ctx)`:

- **Direction gate (the boundary that prevents exfil/flip).** For every
  `(action, direction)` cell, assert `ZfsSendRequest._build_argv` is accepted iff
  `ctx.server_is_sender` and `ZfsRecvRequest._build_argv` iff not — and that the
  wrong op for a cell raises `ZfsValidationError`. This is the ZFS analogue of
  the `AR-1§3.7` rule-2 tests and the most important table.
- **Append-only recv / restore-pull refusal.** Assert `recv` *never* emits `-F`
  (the `rollback` field no longer exists, so no input can produce it), and that
  `recv` with `action="restore"` raises `ZfsValidationError` ("server receive is
  only permitted for dump") — i.e. the restore-pull cell is refused server-side.
  This is the C1/H2 boundary: a compromised client cannot roll back / destroy the
  backup history, nor force-write a peer's live dataset.
- **Dataset pinning / containment.** A `target`/`base` containing `/`, `@`, `#`,
  whitespace, a leading `-`, **or a trailing/embedded newline** (`"snap\n"`,
  `"snap\nx"`) is rejected — the newline case is the one a `$`-anchored `re.match`
  would have let through, so it must be in the table; the validators use
  `re.fullmatch` (§3.4). An accepted short name appears in the argv only as
  `f"{pinned}@{short}"` and `pinned` is taken from config, never from the request.
  Assert no request field can make `pinned` differ from the passed-in dataset.
- **Flag closure.** Assert the emitted argv contains only the expected closed set
  per op (`-c -L` on a non-resume send; `-w` iff `raw`; `-i @base` iff `base`; recv
  is always exactly `-s -u -o readonly=on -o canmount=noauto` with no `-F`; `-A`
  iff `abort`; a resume `send -t` carries *only* the token — no `-c`/`-L`/`-w`/`-i`/
  target), and that no other token can appear. `resume_token` with
  `target`/`base`/`raw` set is rejected; `target` absent on a non-resume send is
  rejected; `ZfsRetentionRequest` has **no** `_build_argv` (retention is not an argv
  op — it runs via `run_retention`, §3.6).
- **Resume-token server-side pin.** `assert_resume_token_targets` is the only thing
  pinning a resume send (the dataset is inside the token, not the argv, §3.6).
  Drive it against captured `zfs send -nvP -t` output fixtures: a dry-run naming
  `f"{pinned}@…"` passes; one naming any other dataset (a sibling, a parent, a
  different pool) raises `ZfsValidationError` ("resume token does not reference the
  pinned dataset"); a non-zero dry-run exit raises ("invalid or stale"). Also test
  `_datasets_named_in_send_dryrun` parsing in isolation.
- **Decode.** `ZfsRequest` decoding rejects unknown `op`/`action`, malformed
  base64url, out-of-charset names, and a trailing newline in a name/token, with the
  normative decode error (§3.2); a marker carrying a stale `rollback` key, or a
  `recv` smuggling a `target`/`base`, is a decode-time rejection (`extra="forbid"`,
  §3.4) — not a silently-ignored field.
- **Receive-time stamping helpers (pure).** `parse_sync_snap_epoch` parses
  `<prefix><fqdn>:<YYYYMMDDThhmmssZ>` (ISO-basic UTC) → UTC epoch and returns `None`
  for a foreign/odd name (table of valid names — incl. an fqdn with dots/hyphens —
  and invalids). `received_at_set_argv` emits exactly
  `["zfs","set","net.clan-destiny.backups:received_at=<epoch>","<pinned>@<short>"]`.
  (The orchestration `run_recv_and_stamp` is covered in §7.3.)

### 7.1.1 Unit tests — GFS retention selection (`select_for_retention`)

Pure function (§2.7), no I/O — table-driven. GFS is count-based and reads **no
clock**, so the tests pass no time and assert behaviour purely from the snapshot
set and the policy. Port restic's own `snapshot_policy_test.go` table where useful.

- **Count buckets keep one per period — keyed on `received_at`.** For an inventory
  spanning several days / weeks / months by `received_at`, assert `keep_daily=N`
  keeps the newest snapshot of each of the N most recent populated days (and
  likewise weekly/monthly/yearly), everything else in those periods is selected,
  and `keep_last=N` keeps the N newest-by-`createtxg` regardless of period.
- **Periods bucket on `received_at`, NOT `creation` (the forge fix — the most
  important table).** Build honest snapshots with sane `received_at`, then add an
  attacker snapshot with the **highest `createtxg`** and a wildly forged `creation`
  (distinct future *and* distinct past), but an honest `received_at` (≈ now).
  Assert the selected set is **identical** to the no-attacker case for the honest
  snapshots — forging `creation` changes nothing, because retention reads only
  `received_at`. Then the converse: vary `received_at` and confirm *that* moves the
  buckets. This is the regression test for the v2 data-loss hole (forged `creation`
  draining the keep budget); it must show the attack is now inert.
- **Unstamped → kept (fail-safe).** A snapshot with `received_at = None` is **never**
  selected for deletion and does **not** consume bucket budget, regardless of policy
  or `createtxg`.
- **Always keep the `createtxg`-newest base.** Assert the `createtxg`-max eligible
  snapshot is *never* selected, even with an all-zero policy (keeps exactly the
  base).
- **No clock at prune time.** Assert the selection is a pure function of
  `(snapshots, policy)` — no `now_epoch`/`time.time()` — so two calls at different
  real times over the same set yield the identical eviction set.
- **Oldest-snapshot force-keep (restic parity).** Assert the `nr == n-1`
  oldest-keep rule (`snapshot_policy.go:254-256`): with `keep_daily=1` over snaps
  spanning 3 days, the oldest snapshot is kept (in addition to the newest day's) as
  long as a budgeted bucket still has room — the counterintuitive restic behavior an
  implementer might "simplify away."
- **ISO-week boundary.** Two snapshots with `received_at` on Dec 31 / Jan 1 that
  fall in the same ISO week (so they share the weekly bucket despite different
  `dt.year` — `iso[0]` is the ISO year) vs. an adjacent-week pair across the
  year boundary. Pins the `isocalendar()` keying.
- **Prefix scope.** With `name_prefix="clan-destiny-backups:"` (dump-push), foreign
  snapshots are never selected; with `name_prefix=None` (dump-pull over a dedicated
  backup), all snapshots are in scope (§2.7).
- **Negative counts rejected.** The `ZfsRetention` model (§4.3.1) rejects a
  negative `keep_*` (cover at the model level).

## 7.2 Unit tests — the snapshot model and strategy selection

Cover the client-side decision logic (§2.3) with `dobles` stubbing the `zfs`
subprocess calls (`expect`/`allow` on the thin command-runner, as the base suite
stubs `ssh_ca`/`auth_info`, `tests/test_sshd_agent.py`):

- GUID matching picks the newest common snapshot; no common GUID with a non-empty
  destination → refuse (no destroy); empty destination → full send.
- Resume: a `receive_resume_token` read from the inventory's **dataset row**
  (`parse_inventory`, not a snapshot row) short-circuits to a `send -t` carrying
  only the token; a stale token path falls back to `-A` + clean retry (§2.6).
  Assert `parse_inventory` extracts the token from the filesystem row and the
  snapshots from the `@` rows (and that an empty/absent dataset → empty
  inventory, the bootstrap signal).
- Source sync-snap pruning (dump-push, §2.5.1) destroys only
  `clan-destiny-backups:*` snapshots on the local source dataset and never the
  just-sent one or foreign snapshots.
- Restore-pull is refused client-side: `_replicate(RESTORE, …)` on a `pull` job
  logs the failure and issues no ops (§2.8).

## 7.3 Unit tests — the dispatch

`sshd-agent` dispatch (§3.10): with a stubbed cert/identity (reuse the base
suite's `auth_info`/`known_hosts` fixtures), assert a `zfs`-typed job routes to
`req.serve(ctx)` (which builds + execs/subprocesses for the op) and an
`rsync`-typed job still routes to `validate_server_command` + `os.execvp("rsync", …)`
unchanged. Confirm steps 1–5 run **before** the dispatch for both types (a CA-pin
failure must reject a zfs request just as it rejects an rsync one) — and that the
agent contains **no `match` on the request type** (the dispatch is polymorphic via
`serve`). Also assert, by stubbing the readiness helpers (`zfs.dataset_exists`/
`zfs.parent_exists`) and `zfs.run_retention`/`zfs.run_recv_and_stamp`:

- **Op-aware readiness / bootstrap.** `send` requires `dataset_exists`; `list`/
  `recv` require only `parent_exists` — so a first-ever `recv` whose leaf does
  not yet exist (but whose parent does) is *not* rejected. A `recv` whose
  parent is missing *is* rejected. Also assert the `list`-leaf-absent path **exits
  0 with empty stdout** (the positive bootstrap signal, §3.3) — not a non-zero
  exit, and not an exec of `zfs list`.
- **rsync readiness is tri-state.** Assert the `rsync` branch routes through
  `_check_path_health` and emits the **two distinct** strings for MISSING vs
  NOT_MOUNTED (destiny-core `1f00caf`/`2315aae`), not a single boolean — a
  regression guard so the zfs work does not collapse that distinction.
- **`is_mounted` is ZFS-aware (§3.3).** The mount-detection policy is a pure
  function over three enumerations (fstab targets, `zfs list -H -o mountpoint`,
  and the live `findmnt --json --target` mount), so test it directly — no
  `findmnt` or pool needed — with synthetic mountpoint sets. Cover the case the
  fstab-only check got wrong: a ZFS dataset mountpoint **absent from fstab but
  present in the `zfs list` set** is reported *mounted* when it is the live mount
  and *not-mounted* when the live mount is its parent (the dataset is unmounted
  and a child path would leak onto the parent). Assert path-boundary matching
  (`/stash` must not match `/stashed`) and that the deepest declared mountpoint
  wins over a shallower one. Then assert the **degradation contract**: with the
  `zfs` enumeration raising `FileNotFoundError` (no `zfs` CLI — the zfs-free
  build, §5.4) the result is fstab-only and does not raise, whereas a `zfs` that
  is present but exits non-zero propagates as a hard error.
- **Head/body agreement.** Assert a `zfs` request whose decoded `req.job_name`/
  `req.action` would differ from the head used for ownership is rejected with the
  decode error (defense-in-depth, §3.10) — and that the happy path's head and body
  agree.
- **Resume-token pin is called.** Assert a `ZfsSendRequest` carrying a
  `resume_token` calls `assert_resume_token_targets(token, job.remote_path)` before
  `os.execvp`, and that a pin failure rejects with the §3.6 error (stub the helper).
- **Retention gating.** `op="retention"` routes to `run_retention` only when
  `not server_is_sender and req.action == "dump"` (dump-push); on any other cell
  it is rejected ("retention is only permitted on the dump-push server"), and the
  **GFS policy** passed to `run_retention` comes from `job.zfs_retention` (config),
  never the request; a `None` policy is a no-op (no `zfs destroy`).
- **`server_is_sender` from the decoded request.** Assert the matrix is computed
  from `req.action` (not a separately-decoded head), so a single `action` governs
  both the op gate and readiness.
- **Dump `recv` is run-and-stamped, not exec'd.** Assert a dump `recv` (abort
  false) routes to `run_recv_and_stamp` (subprocess, fd-inheriting), not
  `os.execvp`; with the subprocess + clock + `_newest_snapshot_short` stubbed,
  assert it (a) captures `t0` at receive-start, (b) emits the drift WARNING **iff**
  `|parse_sync_snap_epoch(short) − t0| > _CLOCK_DRIFT_WARN_S`, (c) calls
  `received_at_set_argv(pinned, short, t0)`, and (d) treats a stamp-call failure as
  a warning while still exiting 0 (the receive succeeded). `recv -A`, `send`, and
  `list` still `os.execvp`.

## 7.4 The NixOS VM tests — one shared bring-up, two checks

The OpenBao + SSH-CA bring-up (CA, role, AppRole, policy, `TrustedUserCAKeys`,
`ExposeAuthInfo`, per-site config; `nixos-test.nix:31-259`) is **identical** for
both backends — that identity is exactly what proves the ZFS backend rides the same
locked-down trust model with no provisioning delta (§6). So factor it once into
`skeleton/nixos-test-common.nix` and import it from **two thin data-plane tests**
that supply only the jobs, a storage overlay, and the matrix script:

```nix
checks.rsync-dump-restore = runNixOSTest (import ./nixos-test-rsync.nix { … });
checks.zfs-dump-restore   = runNixOSTest (import ./nixos-test-zfs.nix   { … });
```

This is the right reading of "reuse the bring-up verbatim": one source of truth,
no copy-paste to drift. **Keep the two as separate checks; do not merge the runs.**
A merged run would force ZFS provisioning (`boot.supportedFilesystems=["zfs"]`, the
kernel module, a vdev, `networking.hostId`) onto the rsync regression baseline —
making "the rsync path is byte-for-byte unchanged" false at the system level — and
would couple the §7.5 regression signal to ZFS-pool setup. If a single generic
*entry point* is wanted, add an umbrella `checks.backups-dump-restore` that depends
on both; it must not collapse the two derivations. The shared scaffold is named
generically (`nixos-test-common.nix`); the check `rsync-dump-restore` keeps its
name (it is the regression-guard anchor, §7.5).

The ZFS data plane (`nixos-test-zfs.nix`) differs from rsync only in:

- **Storage** (the `siteModule` seam): `boot.supportedFilesystems = [ "zfs" ]`,
  `networking.hostId`, a file vdev (`truncate -s 2G /pool.img && zpool create -f
  tank /pool.img` in an early subtest), and `zfs` listed on PATH (it is there via
  the backups package, §5.4; list it explicitly as the rsync test lists
  `pkgs.rsync`, `nixos-test.nix:79`). `siteModule` is a function `nodeName ->
  module` (so each node gets a distinct `networking.hostId`); the rsync test
  passes `siteModule = _: {}`.
- **Jobs**: a push (siteA→siteB) and a pull (siteB owns, source on siteA), with
  `localPath`/`remotePath` as **dataset names** (`tank/source`,
  `tank/backup-from-a`, …).
- **Seed + assert** by snapshot content: write files into the source dataset's
  mountpoint, run `clan-destiny-backups dump --job …`, and assert the data, a
  matching **GUID** (`zfs list -H -p -o name,guid -t snapshot`), and the chosen
  **strategy log line** (§2.3) appear on the destination. Because a cell's data only
  moves if `sshd-agent` accepted the correct op (`send` vs `recv`) for that cell's
  `server_is_sender` value (§3.6), the data assertions *are* the matrix assertions
  (`nixos-test.nix:20-23`); the strategy log additionally pins *how* it moved
  (full / incremental / resume), not merely *that* it did.

### 7.4.1 The matrix and the negative cases

Exercise the three **served** cells (§2.5); restore-pull is a negative case:

| # | action | direction | server op | server_is_sender | served? |
| --- | --- | --- | --- | --- | --- |
| 1 | dump | push | `recv` (`-s -u`) | no | yes |
| 2 | dump | pull | `send` | yes | yes |
| 3 | restore | push | `send` | yes | yes |
| 4 | restore | pull | `recv` | no | **refused** (§2.5.3) |

Then the negative subtests proving the §3 boundaries, hand-building a marker over
a legitimately minted cert (as the rsync test does, `nixos-test.nix:278-298`):

- **Restore-pull refused.** Configure a pull job and attempt a restore. Assert the
  client refuses it (§2.8), and that a hand-built `recv` request with
  `action="restore"` is rejected by `sshd-agent` ("server receive is only
  permitted for dump", §3.6) — proving a compromised backup-store host cannot
  force-write a peer's live dataset.
- **History preservation under a hostile recv.** On cell 1's backup dataset, seed
  several snapshots, then hand-build a `recv` request and confirm there is *no*
  way to express `-F` (the field is gone) — the receive is always `-s -u`. Assert
  the pre-existing snapshots survive a subsequent (divergent) push attempt, which
  fails closed rather than rolling back.
- **Wrong-direction op.** Send a `send` request on a cell where the server is the
  receiver (cell 1's job). Assert `sshd-agent` rejects it with the direction-gate
  error (§3.6) and emits the `clan-destiny-backups: {"error"…}` prefix — proving
  a compromised client cannot flip a receive into a send to exfiltrate the pinned
  dataset.
- **Dataset escape.** Hand-build a request whose `target` contains `/`, `@`, or a
  trailing `\n` (attempting a sibling dataset, or the newline a `$`-anchored regex
  would have admitted). Assert decode/validation rejects it (§3.4, §3.5), and that
  the legitimate job still works afterwards (the agent is not wedged), mirroring the
  rsync test's path-escape case (`nixos-test.nix:279-298`).
- **Resume-token escape.** Hand-build a `send` whose `resume_token` embeds a dataset
  other than the pinned one; assert `sshd-agent` rejects it server-side ("resume
  token does not reference the pinned dataset", §3.6) — proving the one op whose
  dataset is inside the token is still pinned. (Construct the token by interrupting
  a receive of a *different* dataset, or by a captured fixture.)
- **Retention on a hostile cell.** Hand-build a `retention` request on the **pull**
  job (not dump-push) and assert `sshd-agent` rejects it ("retention is only
  permitted on the dump-push server", §3.10) with the error prefix. `retention` has
  the broadest destructive authority, so it must be exercised on a hostile cell in
  the VM, not only at the unit level (§7.3).

### 7.4.2 GFS retention coverage

After a dump-push, seed the backup dataset with sync snapshots spanning several
days/weeks (snapshot at controlled `creation` times), configure a
`zfsRetention = { keepDaily = …; keepWeekly = …; }`, re-run the dump (whose final
step is the `retention` op, §2.5.1 step 6), and assert: snapshots outside the kept
buckets are gone, the `createtxg`-newest base remains, in-bucket survivors remain,
and a foreign (non-prefix) snapshot is untouched. For dump-pull, assert the same
against the local backup dataset (client-side prune, §2.5.2, `name_prefix=None`).
Assert the just-received snapshots actually carry a local
`net.clan-destiny.backups:received_at` (`zfs get -H -o value -s local …`) and that GFS
bucketed on it. The forge check: **back-date a snapshot's `creation`** (e.g.
`zfs send` from a host with a skewed clock, or set it on the source) and confirm it
does **not** change which snapshots survive — retention reads `received_at`, not
`creation` (§2.7). This is the end-to-end counterpart to the §7.1.1 forge unit test.

### 7.4.3 Resume coverage (mandatory)

Resume is a load-bearing property on slow links (§0.4 decision 5), and it can be
exercised deterministically, so the VM test covers it — not "optional". Use the
**dump-pull** cell (the receiver is the local client `zfs receive`, so the
interrupt is local and precise) and make it deterministic with a **token-presence
poll**, never a fixed sleep:

1. Do one small dump first so the destination dataset exists, so the interrupted
   receive is **incremental-into-existing** — this sidesteps the fresh-full
   `BP_IS_HOLE` cleanup-destroy guard (openzfs `dmu_recv.c:2752-2773`), so the
   partial state is durable.
2. Seed a large, incompressible source (`dd if=/dev/urandom … bs=1M count=256`) and
   snapshot it, so one receive cannot finish in the poll window; lower
   `zfs_txg_timeout` to speed syncs.
3. Launch the dump in the background, `wait_until_succeeds` until
   `zfs get -H -o value receive_resume_token <ds>` is non-`-` (the token persists
   per write-bearing txg, `dsl_dataset.c:2126-2139`), **then** `pkill -9` the local
   `zfs receive` (not `machine.block()` — that severs all of a node's traffic; a
   local `pkill` is precise).
4. Assert the token survives the kill; re-run the job; assert it **resumes** (the
   strategy log line says `resume`, §2.3 — this is why the log line is a hard
   requirement, so "resumed, not restarted" is grep-able rather than inferred) and
   completes (token cleared, data present, GUID matches the source).

The full driver-Python sketch is in `skeleton/nixos-test-zfs.nix`. The unit-level
resume tests (§7.2) remain mandatory too; the two cover different layers.

### 7.4.4 An rsync endpoint on a ZFS dataset (the cross-backend case)

The §7.5 rsync regression baseline puts every endpoint on a plain fstab mount
(`nixos-test-rsync.nix` uses `siteModule = _: {}`), so it can never exercise an
**rsync** job whose endpoint physically lives on a **ZFS dataset** — exactly the
arrangement that the production `Authorization failed: remote_path is not
mounted` failure came from (§3.3), and which `nixos-test-zfs.nix` is uniquely
positioned to cover because it already provisions a pool and builds the `useZfs`
package (§7.4, §5.4). Add one rsync job to the ZFS test whose `remotePath` is an
ordinary directory **inside a ZFS dataset's mountpoint** (e.g. a directory under
`tank/rsync-target`'s mountpoint, *not* a dataset name — the job stays
`type = "rsync"`):

- **Accepted on a mounted dataset.** With the dataset mounted, run
  `clan-destiny-backups dump --job …` and assert the data lands — proving
  `sshd-agent`'s readiness check now reads the ZFS mount through `zfs list`
  rather than rejecting it as not-mounted because it is absent from fstab.
- **Refused on an unmounted dataset.** `zfs unmount` the target dataset (its
  mountpoint directory still exists on the parent), attempt the same dump, and
  assert `sshd-agent` rejects it with the `remote_path is not mounted` string —
  proving the corrected check still catches the genuine leak case, now via the
  `zfs list`-vs-`findmnt --target` comparison rather than the fstab table.

## 7.5 Regression guard

The rsync VM test (`checks.rsync-dump-restore`, `AR-1§7.6`) and the existing
`dobles` unit tests must stay green after the §1 refactor — they are the proof
that moving `RsyncBackupJob` onto `SshBackupJob` (§1.3) changed no behaviour. CI
runs both `checks.rsync-dump-restore` and the new `checks.zfs-dump-restore`.
Factoring the shared bring-up into `nixos-test-common.nix` (§7.4) preserves this
guard precisely *because* the rsync test stays a **separate, independently-green
check** that carries no ZFS provisioning: extracting common code must not change
what the rsync test observes. Run the existing `dobles` suite and
`nix build .#checks.<system>.rsync-dump-restore` before and after the §1 code
motion and confirm both are unchanged.
