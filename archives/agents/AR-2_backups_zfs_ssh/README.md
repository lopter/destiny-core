<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# `clan-destiny-backups` SSH-transport refactor + ZFS backend — implementation specification (v3)

This directory is the authoritative implementation plan for generalising the
rsync-over-SSH backup path of `clan-destiny-backups` into a shared
`SshBackupJob` abstraction, and for adding a second SSH-transport backend,
`ZfsBackupJob`, that replicates ZFS datasets with `zfs snapshot`/`send`/`receive`
across the full direction × action matrix. It is written for an implementing
agent that has **not** seen the 2026-06-14/15 design conversations. It contains
no open questions and no changelog; where the design left a choice implicit, this
document resolves it and explains why.

This is the **v3** specification. The v2→v3 differences are kept in a separate,
out-of-band changelog (not in this directory); this document is self-contained
and authoritative — read it as the spec, not as a diff.

## 0. How to read this document

The specification is split into numbered sections. Cross-references use the
section number (e.g. "see §3.4"). Section numbers are stable; treat them as the
canonical anchors.

| File | Section | Contents |
| --- | --- | --- |
| `README.md` | §0 | Scope, the trust-model delta, resolved decisions, grounding |
| `01-ssh-transport-and-job-hierarchy.md` | §1 | `SshBackupJob` base, `SshChannel` (ControlMaster), refactor of `RsyncBackupJob` |
| `02-zfs-replication-algorithm.md` | §2 | `ZfsBackupJob`: snapshot inventory, GUID matching, full/incremental/resume, the client pipeline |
| `03-sshd-agent-rpc-and-validators.md` | §3 | The `sshd-agent` op dispatch, the structured ZFS request, the default-deny ZFS argv builder |
| `04-configuration-schema.md` | §4 | `config.py` changes (`BackupType.ZFS`, dataset semantics, validators) |
| `05-nixos-module.md` | §5 | `clan-destiny//library/nix/nixosModules/backups.nix` changes |
| `06-toolbelt-and-openbao.md` | §6 | Why the toolbelt / OpenBao side needs **no** change |
| `07-testing.md` | §7 | pytest + `dobles` + the ZFS matrix NixOS VM test |
| `08-source-references.md` | §8 | Consolidated source citations (repo + commit + file:line) |
| `skeleton/*.py` | — | Normative Python skeletons referenced by §1–§3 |

The `skeleton/` files are **normative**: they fix module boundaries, class
names, method signatures, and the load-bearing algorithms. Prose in §1–§3
explains intent and edge cases; the skeletons fix the shapes. Where the two
appear to disagree, the skeleton wins for signatures and the prose wins for
behaviour.

### 0.0 Relationship to AR-1 (the 2026-06-13 specification)

This work builds directly on the 2026-06-13 `clan-destiny-backups` refactor,
whose authoritative spec is vendored at
`@destiny-core//archives/agents/AR-1_backups_refactor/`. That refactor is
**already implemented and merged** (destiny-core through `6464929`, clan-destiny
through `2e3981d`); this document specifies a delta on top of the merged code,
not a rewrite.

References to that prior document (**AR-1**) use an **`AR-1§`** prefix:
e.g. `AR-1§3.7` is the rsync server-command validator section of the
2026-06-13 spec. This document is **AR-2**; a plain `§N.M` here refers to it,
and source code cites it as `AR-2§N.M` (per the `archives/agents` naming
convention recorded in `@destiny-core//CLAUDE.md`). The base spec's
trust model (`AR-1§0.2`), the SSH-CA / forced-command / `allowed_critical_options
= "none"` lockdown (`AR-1§6.2`, `AR-1§6.3`), the certificate parsing (`AR-1§3.2`), the
direction × action → sender matrix (`AR-1§3.5`), and the request-marker mechanism
(`AR-1§3.6`) are **load-bearing prerequisites**. Read `AR-1§0.2`, `AR-1§3`, and `AR-1§6.3`
before this document; they are not restated here except where this work changes
them.

## 0.1 Scope

Three deliverables, but only two carry real work:

1. **`@destiny-core//library/python/backups`** — introduce `SshBackupJob`
   (the shared secure-transport base) and refactor the existing
   `RsyncBackupJob` onto it (§1); add `ZfsBackupJob` (§2); extend `sshd-agent`
   from a single-shot rsync exec into a three-operation, dataset-pinned RPC and
   add the ZFS request builder/validator (§3); extend `config.py` (§4).
2. **`@clan-destiny//library/nix/nixosModules/backups.nix`** — let job
   `localPath`/`remotePath` carry ZFS dataset names, add the `zfsRetention` GFS
   policy option, count `zfs` jobs in the "participates in SSH transport" / "is a
   backup server" predicates so the existing CA-trust wiring covers them, and put
   the `zfs` CLI on PATH via a `useZfs` build flag so hosts without ZFS
   (IoT/aarch64, darwin) still build a `zfs`-free package (§5).
3. **`@destiny-core//library/python/toolbelt`** — **no change** (§6). The ZFS
   backend reuses the identical certificate, signer role, and AppRole; the
   forced command is still `clan-destiny-backups sshd-agent`. §6 exists only to
   record *why* nothing changes, so an implementer does not go looking for work
   that should not be done.

Out of scope (explicitly deferred, do not implement): recursive dataset trees
(`zfs send -R`), bookmarks as incremental sources, on-wire external compression
or `mbuffer` *through the forced command*, server-side snapshot **creation**,
**restore-pull** (zfs pull jobs back up but cannot be restored through this tool,
§2.5.3), and the future status database / dashboard already deferred by `AR-1§0.1`.
Retention/pruning of the backup dataset is **in scope**: it is tool-owned,
in-band, and a count-based GFS policy (§2.7, §4.3.1).

## 0.2 The trust-model delta (read this before §3)

The base spec's security guarantee (`AR-1§0.2`) is unchanged and must remain
intact: *a host that runs a backup job must be able to drive a constrained
operation on a peer host, authenticated and authorised, without any host holding
a credential that grants more than that.* Everything below preserves that
guarantee; it does not relax it.

What changes: rsync replication is single-shot — one SSH session, one forced
`sshd-agent`, one validated `os.execvp("rsync", …)` (`AR-1§3.8`), and rsync's own
wire protocol does the diffing. ZFS replication is inherently **multi-round**:
selecting an incremental base requires the snapshot inventory of *both* ends
matched by GUID (§2.3), and the client cannot run `zfs list` on the server
because the forced command permits exactly one command per session. Therefore
`sshd-agent` grows from a single rsync exec into a small **dataset-pinned RPC
surface** of four operations — `list`, `send`, `recv`, `retention` (§3.3) — each
re-entering the full `AR-1§3.3` authentication/authorisation critical path
(CA pin → host-key→fqdn identity → job ownership → readiness) before it acts.
The operations are carried over one authenticated SSH transport reused via
**ControlMaster** (§1.4); the certificate is minted once and every op rides the
same connection as a fresh forced-command invocation with its own
`SSH_ORIGINAL_COMMAND` (§1.4.1 explains why this is not a persistent agent
process and why that matters).

Three properties keep the guarantee intact and are the heart of §3:

- **No raw argv from the client.** Unlike rsync (where rsync itself generates
  the server argv that the agent validates, `AR-1§3.7`), for ZFS *we* control both
  ends, so the client sends a **structured** request (a base64url JSON object,
  §3.4) and the agent *constructs* the `zfs` argv from validated fields. The
  client never hands the server a command string to run. This is strictly more
  default-deny than the rsync path.
- **Dataset pinning by construction.** The agent always prefixes the job's
  configured remote dataset onto any snapshot the client names; a client can
  only ever reference snapshots *of the pinned dataset* (§3.5). It cannot escape
  to a sibling or parent dataset.
- **Tightly-bounded state-mutation authority on the server.** The agent
  vocabulary has **no** `snapshot`, `rollback`, `rename`, `set`, or
  arbitrary-`destroy` operation (§3.3, §0.4 decision 3). Its only mutations are:
  (a) an **append-only** `zfs receive -s -u` into the pinned dataset — there is
  **no `-F`** on the agent path, so a dump can only fast-forward or create, never
  roll back history (a divergent receive fails closed, openzfs
  `libzfs_sendrecv.c:5181-5191`); (b) `zfs receive -A`, bounded to in-flight
  partial-receive state (§2.6); and (c) a `retention` op whose prune set is
  computed **server-side** from a config window, the server's own clock, and an
  always-kept `createtxg`-newest snapshot (§2.7) — so a compromised client can
  at most enforce the already-configured policy, never evict honest in-window
  history or the incremental base. `-F` survives only client-side, off the agent,
  for restore-push (§2.5.3).

The OpenBao role, the AppRole, the certificate contents, and the forced command
are **byte-for-byte the same** as the rsync path (`AR-1§6.2`, `AR-1§6.3`). A host that
can mint a backups certificate today can already run `clan-destiny-backups
sshd-agent` as root on a CA-trusting peer; teaching that agent to also speak ZFS
ops grants no new credential and no new host any new power (§6.1).

## 0.3 Vocabulary (delta over `AR-1§0.3`)

- **dataset** — a ZFS dataset name (`pool/path/leaf`), the unit a `zfs` job
  backs up. For `zfs` jobs, `local_path`/`remote_path` hold dataset names, not
  filesystem paths (§4.2). The base spec's job/client/server/action vocabulary
  (`AR-1§0.3`) is unchanged; the client is still always `local_host`, the server
  still always `remote_host`, and `AR-1§3.5`'s sender matrix still governs which
  end sends.
- **sync snapshot** — a snapshot named `<sync_snap_prefix><fqdn>:<YYYYMMDDThhmmssZ>`
  (default prefix `clan-destiny-backups:`, ISO-basic UTC timestamp; §2.2) created at
  dump time to fix a consistent send point, analogous to syncoid's
  `syncoid_<id>_<host>_<stamp>` (`syncoid:1830`, sanoid `d39b51a`).
- **op** — one of `list`, `send`, `recv`, `retention`: the four RPC operations
  the `sshd-agent` serves for a `zfs` job (§3.3). `retention` is parameterless and
  server-computed (§2.7); `recv` is append-only and served only for dump.
- **most-recent-common snapshot** — the newest snapshot present on both ends
  with equal GUID; the incremental base (§2.3). "Newest" for the always-kept
  retention anchor is by `createtxg` (receiver-assigned, unspoofable), not by
  timestamp.

## 0.4 Resolved design decisions (the "no open questions" anchor)

Each is argued in the cited section; collected here so the implementer treats
them as settled.

1. **`SshBackupJob` is thin.** It owns only what rsync and ZFS genuinely share:
   the `ssh_ca.Client`, `remote_host`/`remote_endpoint`/`direction`, the dial-
   target helper, and the `AR-1§3.5` sender helper. ControlMaster machinery lives
   in `SshChannel` and is used by `ZfsBackupJob` only — `RsyncBackupJob` lets
   rsync drive its own ssh (§1.2, §1.3). The base buys *shared secure
   transport*, not *shared backup logic*; ZFS's snapshot algorithm is ~80% of
   `ZfsBackupJob` and the base does not abstract it.
2. **ControlMaster, not a persistent agent.** The client opens one authenticated
   master connection (cert minted once) and issues each op as a new session
   channel; each runs a fresh `sshd-agent` re-doing the full critical path
   (§1.4, §1.4.1). The control socket lives under `/run`, `0700`, RAII-cleaned
   with `ssh -O exit` (§1.4.2). This is more secure than an in-channel custom
   RPC, which would break `AR-1§3.8`'s exec-not-subprocess property once the agent
   execs `zfs`.
3. **Agent vocabulary is `{list, send, recv, retention}` — no client-driven
   snapshot/rollback/rename/set, no arbitrary destroy.** The agent never creates
   snapshots on the server, and destroys only (a) in-flight partial-receive state
   via `recv` `-A` (§2.6) and (b) the pinned dataset's own sync snapshots the GFS
   policy thins via the server-computed `retention` prune (§2.7, §3.7). The one
   metadata write it performs — the `received_at` stamp after a dump receive (§2.7)
   — is **not a client-facing op and not client-controllable**: fixed property
   name, server-clock value, pinned-snapshot target, non-destructive. Because it
   cannot create a snapshot, dump-pull replicates the server's *latest existing*
   snapshot rather than a freshly created one (§2.5.2); dump-push creates its sync
   snapshots on the client's *local* side (§2.5.1).
4. **The direction × action matrix is supported except restore-pull** (§2.5).
   dump-push, dump-pull, and restore-push are served; **restore-pull is
   unsupported** — the agent never receives `-F` into a peer's live dataset, so a
   pull job backs up but cannot be restored through this tool (§2.5.3, decision
   9). The VM test exercises every served cell and asserts restore-pull is
   refused (§7.4).
5. **Resume is in v1.** `recv` uses `zfs receive -s`; the resume token is the
   `receive_resume_token` property of the **dataset** (never a snapshot — openzfs
   `module/zcommon/zfs_prop.c:619-622`), read via the `list` op's filesystem row
   (server-receive case) or locally (client-receive case) and fed back as
   `zfs send -t` *with no other send flags* (§2.6). A multi-hundred-GB transfer
   must not restart from zero. Because `zfs send -t` takes its source dataset from
   *inside* the (unauthenticated) token rather than from the argv, the agent
   **re-pins** a client-supplied token to the job's dataset server-side before the
   resume send (`assert_resume_token_targets`, §3.6) — the one place §3.5 pinning is
   by validation, not by construction.
6. **v1 is non-recursive.** One dataset per job, exact-match pinning (§3.5).
   `-R` and child datasets are out of scope.
7. **No on-wire external compression or `mbuffer` through the forced command.**
   `zfs send -c -L` (intrinsic compressed-blocks; `-L` keeps >128 KiB records
   intact so `-c` survives on wide-record datasets) is always used; `-w` (raw) when
   `zfsRawSend` is set (§2.4, §4.3). Any `mbuffer` is a client-local pipe
   element only (§2.4.1); the server side of a *transfer* runs exactly
   `zfs send`/`zfs receive` (the `retention` op is a separate control step, §2.7).
8. **Retention is tool-owned, in-band, and GFS** (§2.7). It runs only after a
   *successful* dump, performed by whichever host owns the backup copy: on
   dump-push via the parameterless `retention` op (the server computes the prune
   set and prunes); on dump-pull locally by `ZfsBackupJob`. The policy is the
   **count-based** Grandfather-Father-Son `zfsRetention` object (§4.3.1, ported from
   restic's `ApplyPolicy`) — recent/daily/weekly/monthly/yearly counts — so it needs
   no duration parser and reads no clock at prune time. The restic `retention`
   duration string stays a `restic-b2` concept. **GFS buckets calendar periods on
   `received_at`** — the per-snapshot time the *receiver* stamps with its own clock
   right after each receive (§2.7), **unforgeable by the sending party** — never on
   the sender-authored `creation`. (Bucketing on `creation` would be a data-loss
   hole: a compromised dump-push client could forge distinct periods, consume the
   whole keep budget, and prune all honest history. `received_at` closes it — the
   client never chooses it.) `createtxg` (receiver-assigned, unspoofable) sets
   iteration order and the always-kept incremental base; an unstamped snapshot is
   kept (fail-safe).
9. **restore-pull is unsupported** (§2.5.3, §3.6). The agent serves `recv` only
   for `action == "dump"`; the client refuses restore on a pull job;
   config-validation and Nix eval warn on any zfs pull job. The agent therefore
   never force-writes a peer's live dataset.
10. **The agent `recv` is append-only — no `-F`.** A dump receive may only
    fast-forward an existing backup or create a new one; a divergent stream fails
    closed (openzfs `lib/libzfs/libzfs_sendrecv.c:5181-5191`) rather than rolling
    the backup dataset back and destroying newer snapshots. `-F` exists only
    client-side, off the agent, for the local receive of a restore-push (§2.5.3).
11. **The transport and orchestrator are hardened against slow/hostile peers and
    overlap.** `SshChannel` carries `ConnectTimeout`/`ServerAliveInterval`/
    `ServerAliveCountMax` so a silently-dead peer drops in ~3 min rather than
    hanging a transfer (§1.4); the orchestrator wraps each job in `try/except` and a
    wall-clock watchdog that kills a stuck job's whole subprocess tree (via
    process-group `kill`) so one slow/failing job cannot abort or starve the rest,
    and takes a per-dataset `flock` before each job so a hand-run `dump` cannot
    race the timer (§2.9); the systemd oneshot gets an explicit `TimeoutStartSec`
    and `KillMode=control-group` so a hung run fails (and reaps its ControlMaster)
    instead of silently disabling backups (§5.4). These protect all three backends.

## 0.5 Grounding

Every factual claim about external code is pinned to a commit. The full citation
list is §8. Repositories and the commits this spec was written against:

| Repo | Path | Commit (HEAD at authoring) |
| --- | --- | --- |
| destiny-core | `~/projs/destiny-core/wip` | `6464929` (2026-06-15) |
| clan-destiny | `~/projs/clan-destiny/wip` | `2e3981d` (2026-06-15) |
| destiny-config | `~/projs/destiny-config` | `d218f0a` (2026-06-14) |
| sanoid/syncoid | `~/src/perl/sanoid` | `d39b51a` (VERSION 2.3.0) |
| openzfs | `~/src/c/zfs` | `a3073e5b0` (2.4.99) |
| openssh-portable | `~/src/c/openssh-portable` | `5af8f3f29` (OpenSSH 10.3) |
| restic | `~/src/golang/restic` | the `ExpirePolicy`/`ApplyPolicy` GFS algorithm ported by `select_for_retention` (§2.7) |

The base spec's grounding (`AR-1§0.6`: openbao `988c88d7ef`, rsync `3305a7a0`,
clan-core `8d5cb86a1`, click/pydantic/pytest/dobles) carries over unchanged for
the parts this document reuses. When line numbers have drifted, re-anchor on the
named symbol, not the bare line number.

## 0.6 Naming conventions (Python ↔ JSON ↔ Nix)

Unchanged from `AR-1§0.5`: `config.BaseModel` (`config.py:9-22`, destiny-core
`6464929`) generates camelCase JSON aliases from snake_case fields
(`populate_by_name=True`, `frozen=True`, `strict=True`). Every new field is
declared snake_case in Python, read from camelCase JSON, and emitted camelCase
by the NixOS module. Worked example: Python `zfs_raw_send` ⇄ JSON `zfsRawSend`
⇄ Nix option `zfsRawSend`.

Target **CPython 3.13** (the nixpkgs default; the working tree's caches are
`cpython-313`), keeping the strict typing posture: every new function and
fixture fully annotated and `mypy` clean under the toolbelt devShell (do not
invent an ad-hoc `nix-shell`; see the project memory on type-checking).
