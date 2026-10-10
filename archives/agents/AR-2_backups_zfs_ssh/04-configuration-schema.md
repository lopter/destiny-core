<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §4 Configuration schema (`clan_destiny/backups/config.py`)

Baseline: `config.py` at destiny-core `6464929`. Normative excerpt:
`skeleton/config.py` (the delta only). The `BaseModel` conventions
(`config.py:9-22`) are unchanged.

## 4.1 Summary of changes

1. `BackupType` gains `ZFS = "zfs"` (§4.2).
2. `BackupJob.local_path`/`remote_path` change type so a `zfs` job can carry a
   **dataset name** (no leading `/`), validated per type (§4.2).
3. `BackupJob` gains `zfs_raw_send: bool = False` (§4.3).
4. A new `ZfsRetention` model and an optional `BackupJob.zfs_retention:
   ZfsRetention | None = None` field carry the GFS retention policy for `zfs`
   jobs (§4.3.1). The restic `retention` duration string is unchanged and stays a
   `restic-b2` concept.
5. `validate_job_requirements` gains a `zfs` arm; `validate_config_requirements`
   counts `zfs` jobs when requiring `ssh` (§4.4).
6. The validator **warns** (does not error) on a `zfs` job with `direction =
   "pull"`: restore-pull is unsupported (§2.5.3, §4.4).

Unchanged: `BaseModel`, `BackupDirection`, `BackupAction`, `B2`, `Restic`,
`OpenBao`, `SSH`, `AbsolutePath`, hooks, `remote_endpoint`, the restic `retention`
field, `load()`.

## 4.2 `BackupType.ZFS` and dataset-typed paths

Add the enum member (`config.py:25-27`):

```python
class BackupType(enum.Enum):
    RESTIC_B2 = "restic-b2"
    RSYNC = "rsync"
    ZFS = "zfs"
```

For `rsync`/`restic-b2` jobs, `local_path`/`remote_path` are absolute filesystem
paths (`AbsolutePath`, `config.py:128-130`). For `zfs` jobs they are **dataset
names** (`pool/foo/bar`) — which deliberately do **not** start with `/`, so they
fail the `AbsolutePath` validator (`config.py:59-65`). Resolve this by relaxing
the field type to `str` and moving the path-vs-dataset rule into the per-type
model validator (§4.4), where the type is known:

```python
local_path: str
remote_path: str | None = None
```

Add a dataset-name validator next to `_validate_absolute` (`config.py:59-65`):

```python
_DATASET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*(/[A-Za-z0-9_.:\-]+)*")

def _is_dataset_name(name: str) -> bool:
    # A ZFS dataset: pool[/child...], no leading '/', no '@' or '#', no spaces.
    # fullmatch (not match): `$` matches before a trailing newline, so `re.match`
    # would accept "pool/foo\n"; fullmatch rejects any trailing/embedded newline.
    return bool(_DATASET_RE.fullmatch(name)) and "@" not in name and "#" not in name
```

The dataset charset matches the agent's short-name rule (§3.4) extended with `/`
for the dataset hierarchy, and is matched the same way (`fullmatch`); keeping the
two in sync is deliberate — config and the agent agree on what a legal
dataset/snapshot token is, including rejecting a trailing newline.

This is the one schema change with blast radius: `local_path` stops being
`AbsolutePath` and becomes `str`. Preserve the old guarantee for the non-zfs
types by asserting absoluteness in the validator (§4.4), so `rsync`/`restic`
behaviour is byte-for-byte unchanged. `one_file_system` (`config.py:138`) is
meaningless for zfs (a `zfs send` is per-dataset by nature) — the validator
ignores it for zfs; the Nix description already hedges that it is "not honored"
for some job types (`backups.nix:88-95`).

## 4.3 `BackupJob.zfs_raw_send`

```python
zfs_raw_send: bool = False
```

When `True`, `zfs send` carries `-w` (raw): the stream is encrypted blocks, so
the backup target stores ciphertext and never needs the dataset key (§2.4). It is
a per-job switch (not inferred from dataset encryption, which is fragile to
detect and would couple config loading to a live `zfs get`). Default `False`.
Only meaningful for `zfs` jobs; the validator rejects it set on a non-zfs job
(§4.4) to catch misconfiguration early. JSON alias `zfsRawSend`; Nix option
`zfsRawSend` (§5.2).

## 4.3.1 `ZfsRetention` — the GFS retention policy

`zfs` jobs express retention as a **Grandfather-Father-Son (GFS)** policy: a count
of recent, daily, weekly, monthly, and yearly snapshots to keep. This is the model
restic implements (`ExpirePolicy`/`ApplyPolicy`,
`~/src/golang/restic/internal/data/snapshot_policy.go:13-310`); the selection
algorithm is ported in `select_for_retention` (`skeleton/zfs.py`, §2.7). It is a
**count-based** policy, deliberately distinct from the restic `--keep-within`
*duration* string (`BackupJob.retention`, which remains a `restic-b2` concept):
counts need no duration parser, and the prune reads no clock at prune time (it
buckets on the server-stamped `received_at`, §2.7).

```python
class ZfsRetention(BaseModel):          # config.BaseModel: camelCase, frozen, strict
    keep_last: pydantic.NonNegativeInt = 0    # always keep the N most recent (createtxg)
    keep_daily: pydantic.NonNegativeInt = 0
    keep_weekly: pydantic.NonNegativeInt = 0
    keep_monthly: pydantic.NonNegativeInt = 0
    keep_yearly: pydantic.NonNegativeInt = 0


class BackupJob(BaseModel):
    ...
    zfs_retention: ZfsRetention | None = None   # JSON: zfsRetention
```

`NonNegativeInt` rejects negative counts at decode with no hand-written validator.

Semantics (§2.7): each count keeps one snapshot per distinct calendar period
(`keep_daily=7` keeps the newest snapshot of each of the 7 most recent days that
have one). `keep_last` keeps the N most recent regardless of period. The
`createtxg`-newest snapshot (the next incremental base) is **always** kept,
independent of the policy — so a policy with all-zero counts keeps exactly the
base, and a job with `zfs_retention = None` keeps **everything** (no pruning;
document this). All fields are `NonNegativeInt`, so a negative count is a
decode-time rejection (no hand-written validator). The dump-push agent reads this
policy from its own copy of config
(`run_retention`, §3.10); the dump-pull client reads it locally (§2.5.2) — both
compute the identical prune set with `select_for_retention`.

## 4.4 Validator changes

`validate_job_requirements` (`config.py:150-182`) gains a `zfs` branch and the
path/dataset discrimination:

```python
if self.type == BackupType.RSYNC:
    # ...existing rsync rules (config.py:155-159)...
    if not _validate_absolute_ok(self.local_path) or not _validate_absolute_ok(self.remote_path):
        raise ValueError("rsync paths must be absolute")
elif self.type == BackupType.ZFS:
    if not self.remote_host:
        raise ValueError("remote_host is required for zfs jobs")
    if not self.remote_path:
        raise ValueError("remote_path is required for zfs jobs")
    if not _is_dataset_name(self.local_path) or not _is_dataset_name(self.remote_path):
        raise ValueError("zfs local_path/remote_path must be dataset names")
elif self.type == BackupType.RESTIC_B2:
    # ...existing restic rules (config.py:160-168), local_path must be absolute...
    if not _validate_absolute_ok(self.local_path):
        raise ValueError("restic local_path must be absolute")

if self.zfs_raw_send and self.type != BackupType.ZFS:
    raise ValueError("zfsRawSend is only valid for zfs jobs")
if self.zfs_retention is not None and self.type != BackupType.ZFS:
    raise ValueError("zfsRetention is only valid for zfs jobs")
if self.retention is not None and self.type != BackupType.RESTIC_B2:
    raise ValueError("retention (the restic --keep-within string) is only valid "
                     "for restic-b2 jobs; zfs jobs use zfsRetention")
```

`_validate_absolute_ok(path) -> bool` is a **net-new** non-raising predicate the
implementer must add next to the existing raising `_validate_absolute`
(`config.py:59-65`): the validator needs a boolean test here, not the
`AfterValidator` that raises. (Factor `_validate_absolute` to call it, so the two
agree on what "absolute" means.)

**Retention fields are type-scoped.** The restic `retention` duration string stays
`restic-b2`-only; `zfs` jobs carry the structured GFS `zfs_retention` policy
(§4.3.1). A `zfs` job with `zfs_retention = None` keeps every snapshot (no pruning)
— document that. There is **no duration parser** anywhere on the zfs path: the GFS
policy is counts, and `select_for_retention` reads no clock (§2.7), so the agent
(`run_retention`, §3.10) and the dump-pull client (§2.5.2) compute the identical
prune set from the same `ZfsRetention` object with no shared duration helper to
keep in sync.

**Warn on zfs pull jobs (restore-pull is unsupported, §2.5.3).** A `zfs` job with
`direction == "pull"` backs up fine but cannot be restored through this tool. This
is *not* an error (dump-pull is valid), so the model validator emits a
`warnings.warn(...)` (a `UserWarning`, surfaced by `validate-config` and the Nix
`checkPhase`): `"zfs pull job '<name>': restore is unsupported (restore-pull); "
"this job can back up but must be restored out-of-band"`. The Nix module emits the
same warning at eval time (§5.2). The hard enforcement is elsewhere (the client
refuses restore, §2.8; the agent rejects recv-on-restore, §3.6) — the warning is
purely to surface the limitation at configure time.

The hooks-push-only rule (`config.py:170-180`) is unchanged and applies to zfs
jobs too: a zfs job may carry pre/post hooks on a push direction (e.g. to quiesce
an application before the snapshot), but **the pre-hook stdout path-override is
rejected at runtime for zfs** (§2.8) — a hook cannot redirect a dataset send.
Keep the schema rule simple (push-only, as today); the runtime rejection lives in
`ZfsBackupJob._replicate`.

`validate_config_requirements` (`config.py:192-218`) must require `ssh` whenever
this host participates in any **rsync or zfs** job as client or server — zfs uses
the same `ssh`/OpenBao block (§5). Extend the loop's rsync arm to also count
`BackupType.ZFS`:

```python
elif job.type in (BackupType.RSYNC, BackupType.ZFS):
    if job.local_host == self.fqdn or job.remote_host == self.fqdn:
        ssh_participates += 1
```

(`restic-b2` accounting is unchanged.) The `ssh is None` error message
(`config.py:213-216`) should say "rsync/zfs job(s)".

**Unique zfs backup datasets (divergence prevention, §2.3).** Two zfs jobs that
receive into the *same* backup dataset on the same server would interleave their
streams and corrupt it. In the same `Config`-level validator (which already sees
every job — `jobsByName` is fleet-wide), assert that the `(remote_host,
remote_path)` pair is unique across all `zfs` jobs — a hard **error** (there is no
legitimate shared-target case), not a warning:

```python
seen: set[tuple[str, str]] = set()
for name, job in self.jobs_by_name.items():
    if job.type != BackupType.ZFS:
        continue
    key = (job.remote_host, job.remote_path)
    if key in seen:
        raise ValueError(
            f"zfs job '{name}': (remote_host, remote_path) {key} is already used "
            f"by another zfs job; backup datasets must be unique"
        )
    seen.add(key)
```

This lives in `validate-config` rather than a Nix assertion because the Python
validator is the single source of truth for cross-job rules (AR-1§5.2), and it runs
at both build time (the JSON derivation's `checkPhase`) and runtime. It pairs with
the agent's `readonly=on` receive (§3.6) and retention's keep-newest rule (§2.7)
to make backup-dataset divergence (§2.3 step 4) avoidable by construction rather
than only detectable after the fact.

## 4.5 Field / JSON / Nix correspondence (new fields)

| Python (`config.py`) | JSON key | Nix option (§5) |
| --- | --- | --- |
| `BackupType.ZFS` value `"zfs"` | `type: "zfs"` | `type = "zfs"` |
| `BackupJob.local_path` (dataset for zfs) | `localPath` | `jobsByName.<n>.localPath` |
| `BackupJob.remote_path` (dataset for zfs) | `remotePath` | `jobsByName.<n>.remotePath` |
| `BackupJob.zfs_raw_send` | `zfsRawSend` | `jobsByName.<n>.zfsRawSend` |
| `BackupJob.zfs_retention` (`ZfsRetention`, zfs only) | `zfsRetention` | `jobsByName.<n>.zfsRetention` |
| `ZfsRetention.keep_last/keep_daily/…` | `keepLast`/`keepDaily`/… | `jobsByName.<n>.zfsRetention.keepLast/…` |
| `ZfsSettings.sync_snap_prefix` (global, §4.6) | `zfs.syncSnapPrefix` | `zfs.syncSnapPrefix` |

No new `ssh`/`ca`/`known_hosts` fields: zfs reuses the existing `SSH` block
(`config.py:101-116`) verbatim. The `OpenBao.public_key_path`, `SSH.known_hosts`,
host keypair paths, and CA wiring added by `AR-1§1.4`–`AR-1§1.5` are exactly what the
ZFS `sshd-agent` needs (§3); nothing is added here.

## 4.6 Global ZFS settings — `Config.zfs`

A fleet-wide place for ZFS preferences that are not per-job. v1 holds one:
`sync_snap_prefix` — the prefix of the tool's own sync snapshots (§2.2), default
`"clan-destiny-backups:"`. It is **global, not per-job**, because it is the tool's
identity on the fleet: it scopes which snapshots retention may prune (§2.7), names
what the client creates (§2.2), and is parsed for the drift warning (§2.5.1) — all
of which must agree fleet-wide.

**`sync_snap_prefix` is deliberately distinct from the `received_at` property
namespace, and must stay so.** The receive-stamp is the fixed constant
`net.clan-destiny.backups:received_at` (`RECEIVED_AT_PROP`, §2.1), **not** derived from
`sync_snap_prefix`. The two play different roles: `sync_snap_prefix` discriminates
*whose* snapshots a name belongs to — so it may be repurposed for **tenancy**
(telling tenants' snapshots apart when deployments share a backup dataset or
server), and may therefore vary — whereas `received_at` is the trusted receive-time
namespace GFS buckets on and must stay stable across any prefix/tenant change.
Coupling them (e.g. `f"{sync_snap_prefix}received_at"`) would make a prefix change
orphan every prior stamp — it would read as unstamped → kept forever by the
fail-safe (§2.7), so GFS would silently stop pruning pre-change history — and would
make the `list`/retention column set config-dependent (§2.1, today a fixed
constant). Keep `RECEIVED_AT_PROP` a fixed constant; do not DRY it against
`sync_snap_prefix`.

```python
class ZfsSettings(BaseModel):           # config.BaseModel: camelCase, frozen, strict
    sync_snap_prefix: str = "clan-destiny-backups:"   # JSON: syncSnapPrefix


class Config(BaseModel):
    ...
    zfs: ZfsSettings = ZfsSettings()    # JSON: zfs; default so old configs still load
```

Validation. OpenZFS permits `alnum . : - _ <space>` in a snapshot component
(`valid_char`, `zfs_namecheck.c:58-65`); that charset is the binding constraint.
Constrain `sync_snap_prefix` to a stricter, safe subset:

```python
_SYNC_SNAP_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]*:")   # re.fullmatch
```

— leading alnum, a body of `alnum . _ -`, and a **single required trailing `:`**
(the field delimiter, §2.2). Deliberately stricter than ZFS in three ways: **no
space** (ZFS allows it, but it wrecks log/email readability and copy-paste even
though argv survives it), **no `%`** (ZFS-internal), and **leading alnum** (blocks
the leading-`-` argv footgun). Two structural choices: (a) **no embedded `:`** — the
sync-snap name is `<prefix><fqdn>:<YYYYMMDDThhmmssZ>`, and the timestamp is recovered
as the final `:`-field via `rsplit(":", 1)`; the fqdn has no `:` and the ISO-basic
timestamp has no `:`/`-`/`_`, so forbidding `:` only in the prefix keeps that parse
to three clean fields; (b) the **trailing `:` is baked in** so the `<prefix><fqdn>:`
shape and the retention prefix-match are guaranteed, not left to the operator (the
default `clan-destiny-backups:` already ends in `:`). Also cap the length (≈32) so
the full `pool/dataset@<prefix><fqdn>:<ts>` stays within ZFS's 255-byte limit
(`ZFS_MAX_DATASET_NAME_LEN`, `include/sys/fs/zfs.h:88`; the length check is on the
whole path, `zfs_namecheck.c:192`). The current `_SHORT_SNAP` rule (§3.4) already
permits `:` and is confirmed a correct safe subset of `valid_char`, unchanged.

**Wiring.** The agent passes `cfg.zfs.sync_snap_prefix` into `zfs.ServeContext`
(§3.10), which threads it to `run_retention` (the prune scope, replacing the
hard-coded `SYNC_SNAP_PREFIX`) and to `run_recv_and_stamp` (the drift-warning name
parse). The client (§2.2) names its sync snapshots with it. The `zfs.py`
`SYNC_SNAP_PREFIX` constant remains as the field's default value and the
`select_for_retention`/`parse_sync_snap_epoch` default argument.
