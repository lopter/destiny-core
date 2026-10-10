<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §8 Source references

Consolidated citations. Repository revisions are the §0.5 ones unless noted. The
base spec's own citation list (`AR-1§8`) covers OpenBao, rsync, clan-core, click,
pydantic, pytest, and dobles for the parts this document reuses; it is not
repeated here.

## 8.1 destiny-core `6464929` — `library/python/backups/clan_destiny/backups/`

| Symbol | Location | Used by |
| --- | --- | --- |
| `BaseModel` (camelCase aliases, frozen, strict) | `config.py:9-22` | §0.6, §4 |
| `BackupType` enum | `config.py:25-27` | §4.2 |
| `BackupDirection`, `BackupAction` | `config.py:30-39` | §2.5, §3.4 |
| `_validate_absolute` / `AbsolutePath` | `config.py:59-65` | §4.2 |
| `BackupJob` model (paths, hooks, `remote_endpoint`) | `config.py:124-182` | §4.2-§4.4 |
| `validate_job_requirements` | `config.py:150-182` | §4.4 |
| `Config` / `validate_config_requirements` | `config.py:185-218` | §4.4 |
| `load()` | `config.py:221-223` | §4.1 |
| `BackupJob` base (RAII, `_run`, hooks, containment) | `job.py:56-308` | §1.1 |
| `from_name_and_config` | `job.py:72-87` | §1.2 |
| pre-hook path containment (`_resolve_local_path`) | `job.py:160-190` | §2.8 |
| `RsyncBackupJob.__init__` (state lifted to base) | `job.py:312-328` | §1.2, §1.3 |
| `RsyncBackupJob._transfer` (per-run cert, marker) | `job.py:338-389` | §1.3, §1.5 |
| `RsyncBackupJob._render_one_script` | `job.py:398-469` | §2.8 |
| `ResticB2BackupJob` (unchanged) | `job.py:491-623` | §1.1 |
| `ssh_ca.Client` / `issue_cert` (1h ttl, no crit opts) | `ssh_ca.py:28-89` | §1.5, §6.1 |
| `_run_dir` (`CLAN_DESTINY_BACKUPS_RUNDIR`, /run) | `ssh_ca.py:24-25` | §1.4.2 |
| `server_has_sender` (AR-1§3.5 matrix) | `rsync.py:27-36` | §1.2, §2.5, §3.6 |
| `encode_request` / `decode_request` / `REQUEST_PREFIX` | `rsync.py:20,39-62` | §3.2 |
| `RsyncCommands` (ssh plumbing, dial target) | `rsync.py:65-155` | §1.3 |
| `validate_server_command` (AR-1§3.7 default-deny) | `rsync.py:196-243` | §3.1, §3.6 |
| `sshd_agent` dispatch (steps 1-8) | `sshd_agent/command.py:65-137` | §3.1, §3.10 |
| `_check_path_health` (tri-state MISSING/NOT_MOUNTED stub seam) | `sshd_agent/command.py:34-38` | §3.3, §3.10 |
| `_ca_key_token` (CA pin) | `sshd_agent/command.py:41-49` | §3.10 |
| `auth_info.parse` (host_key + ca_key) | `sshd_agent/auth_info.py:32-85` | §3.10 |
| `orchestrator.run` / `_select_jobs` (preflight; per-job isolation+timeout in §2.9) | `orchestrator.py:23-81` | §2.9, §4.4 |
| `utils.check_path_health` / `PathHealth` (missing vs unmounted, `1f00caf`/`2315aae`); `is_mounted` ZFS-aware (declared = fstab ∪ `zfs list -H -o mountpoint`, fstab-only when `zfs` absent) | `utils.py:15-95` | §2.8, §3.3, §5.4 |
| `interactive_issue_cert` | `interactive.py:70-111` | §2.8 |
| `main` CLI group / subcommands | `__main__.py:14-108` | §3.1 |

## 8.2 clan-destiny `2e3981d` — `library/nix/nixosModules/backups.nix`

| Item | Location | Used by |
| --- | --- | --- |
| `jobsByName` submodule (`type`, `localPath`, `remotePath`, `oneFileSystem`) | `backups.nix:31-149` | §5.2 |
| `type` enum (`restic-b2`/`rsync`) | `backups.nix:35-38` | §5.2 |
| `localPath` (`type = path`) | `backups.nix:54-61` | §5.2 |
| `remotePath` (`nullOr nonEmptyStr`) | `backups.nix:79-87` | §5.2 |
| `remoteEndpoint` | `backups.nix:69-78` | §1.2 |
| `oneFileSystem` | `backups.nix:88-95` | §5.2 |
| rsync predicates (`isRsyncClient`, `isBackupServer`, `participatesInRsync`) | `backups.nix:181-188` | §5.3 |
| ed25519 host-key identity | `backups.nix:191-193` | §5.3 |
| `backupsKnownHosts` inverse map | `backups.nix:198-211` | §5.3 |
| pubkey-uniqueness assertion | `backups.nix:222-231` | §5.1 |
| generated JSON `ssh` block + `ca` | `backups.nix:251-267` | §5.3 |
| `checkPhase` (`validate-config --ignore-missing-paths`) | `backups.nix:276-281` | §5.2 |
| `environment.systemPackages = [ backups ]` | `backups.nix:283` | §5.4 |
| shared generators (`-common`, `-ca`) | `backups.nix:357-380` | §5.3 |
| server trust (`ExposeAuthInfo`, `TrustedUserCAKeys`, `PermitRootLogin`) | `backups.nix:384-396` | §5.1, §5.3 |

## 8.3 sanoid/syncoid `d39b51a` (VERSION 2.3.0) — `~/src/perl/sanoid/syncoid`

| Mechanism | Location | Used by |
| --- | --- | --- |
| `syncdataset` (the replication orchestrator) | `syncoid:374-923` | §2 |
| resume-token check first | `syncoid:430-439` | §2.3 |
| `getmatchingsnapshot` (GUID match) | `syncoid:1817` | §2.1, §2.3 |
| `getsnaps` (`zfs get -Hpd1 -t snapshot guid,creation,createtxg`) | `syncoid:1954` | §2.1 |
| `sortsnapshots` (createtxg order) | `syncoid:1611` | §2.1 |
| `newsyncsnap` (sync-snap naming) | `syncoid:1830-1852` | §2.2 |
| `pruneoldsyncsnaps` | `syncoid:1756` | §2.5.1, §2.7 |
| `--no-stream` single-hop incremental | `syncoid:763` | §2.3.1 |
| "Cowardly refusing to destroy" guard | `syncoid:629-650` | §2.3 |
| `getreceivetoken` (`receive_resume_token`) | `syncoid:2228` | §2.3, §2.6 |
| `resetreceivestate` (`zfs receive -A`) | `syncoid:2303` | §2.6 |
| resume send filters out `-c`/`-w`/`-L` (token only) | `syncoid:1108-1110` | §2.6, §3.6 |
| `getssh` (ControlMaster master setup) | `syncoid:1874-1946` | §1.4 |
| master teardown (`ssh -O exit`) | `syncoid:304-312` | §1.4 |
| control socket in `/tmp` (we use `/run` instead) | `syncoid:1918-1922` | §1.4.2 |
| `buildsynccmd` (the mbuffer/pv/compress pipeline we omit server-side) | `syncoid:1660-1754` | §2.4.1 |
| `escapeshellparam` (shell-string escaping we avoid via argv) | `syncoid:2214` | §2 |

## 8.4 openzfs `a3073e5b0` (2.4.99) — `~/src/c/zfs`

| Fact | Location | Used by |
| --- | --- | --- |
| GUID preserved across send/receive; `DRR_BEGIN` `drr_toguid`/`drr_fromguid` | `include/sys/zfs_ioctl.h` (`dmu_replay_record`) | §2.1 |
| `zfs send` flags (`-i`/`-c`/`-w`/`-t`; `-w` implies compress+embed+largeblock) | `cmd/zfs/zfs_main.c` (`zfs_do_send`) | §2.4, §3.6 |
| `zfs receive` flags (`-s`/`-F`/`-A`/`-d`/`-e`/`-u`) | `cmd/zfs/zfs_main.c` (`zfs_do_receive`); `man/man8/zfs-receive.8` | §3.6, §3.7 |
| `receive_resume_token` property (nvlist of toguid/fromguid/object/offset/bytes) | `man/man8/zfs-send.8`; `lib/libzfs/libzfs_sendrecv.c` | §2.6, §3.4 |
| `receive_resume_token` is a **filesystem/volume** property — NOT on snapshots (so `-t snapshot` never surfaces it; read the dataset row) | `module/zcommon/zfs_prop.c:619-622`; `man/man8/zfs-receive.8:354-360` | §2.1, §2.6, §3.3 |
| `zfs receive -F` incremental rollback **destroys** dest snapshots newer than the base | `module/zfs/dmu_recv.c:3608-3635,3693-3705`; `man/man8/zfs-receive.8:239-246` | §3.6, §3.7, README §0.4 dec. 10 |
| Without `-F`, a divergent incremental / full-onto-existing receive **fails closed** (append-only) | `lib/libzfs/libzfs_sendrecv.c:5181-5191,4781-4788` | §2.3, §3.6 |
| Full receive **creates** the dataset (only parent/pool need exist) | `lib/libzfs/libzfs_sendrecv.c:4766,4832-4836` | §2.3, §3.3 |
| `creation` is **sender-authored** (sender's wall clock), shipped in `DRR_BEGIN.drr_creation_time`, written verbatim on receive — forgeable | `module/zfs/dmu_send.c:2047`; `module/zfs/dmu_recv.c:165,3737,3763`; `module/zfs/dsl_dataset.c:1774` | §2.7 |
| `createtxg` is **receiver-assigned**, pool-monotonic, no wire field — unspoofable; suitable for ordering | `module/zfs/dsl_dataset.c:1758,1775`; `man/man7/zfsprops.7:126-132` | §2.1, §2.7 |
| `send -t <token>` accepts/OR-merges `-c`/`-w` (so they are redundant; omit them) | `cmd/zfs/zfs_main.c` (`zfs_do_send` getopt); `lib/libzfs/libzfs_sendrecv.c:1810-1826,1926` | §2.6, §3.6 |
| `zfs receive -A` aborts **only** in-flight partial state, not completed snapshots | `man/man8/zfs-receive.8:393-401` | §2.6, §3.7 |
| **User** properties ARE settable on a snapshot (the user-prop branch is accepted before the "only user properties can be modified on snapshots" gate); a DSL metadata op, not gated by `readonly=on` | `lib/libzfs/libzfs_dataset.c:873-898,901-910` | §2.7 (`received_at` stamp) |
| User properties are "always inherited" — so a value set on a snapshot must be read `-s local`, and the tool must never set `received_at` on the dataset (it would shadow snapshots) | `man/man7/zfsprops.7:2362-2396` | §2.1, §2.7 |
| `zfs receive -o property=value` sets the property on the **dataset** ("as if `zfs set` immediately before the receive"), not the snapshot — so it cannot give a per-snapshot `received_at` | `man/man8/zfs-receive.8:274-277` | §2.7 |
| Snapshot-name charset = `alnum . : - _ <space>` (`valid_char`); `%` internal-only; `/ @ #` are delimiters; whole `pool/ds@short` ≤ 255 bytes; no leading-letter rule on snapshot components (only pools) | `module/zcommon/zfs_namecheck.c:58-65,183-295` (len `:192`; pool-only leading-letter `:439-444`); `include/sys/fs/zfs.h:88` | §3.4, §4.6 |
| `zfs send -c` only shrinks the wire for `compression=on` datasets | `man/man8/zfs-send.8:199-228` | §2.4 |
| `-c` without `-L` **decompresses and splits** records from datasets whose `recordsize` ever exceeded 128 KiB (`large_blocks` active), defeating `-c` on wide-record datasets — hence `-c -L` is emitted together; raw `-w` already implies large-block | `man/man8/zfs-send.8:213-219`; `module/zfs/dmu_send.c:1603-1611,1969` | §2.4 |
| `-H -p -o` scripted/parsable output contract | `man/man8/zfs-list.8`, `zfs-get.8` | §2.1 |
| raw send stores ciphertext; key not needed on receiver | `man/man8/zfs-send.8`; `lib/libzfs/libzfs_crypto.c` | §2.4 |

## 8.5 Base spec anchors (`@destiny-core//archives/agents/AR-1_backups_refactor/`)

| Anchor | File | Used by |
| --- | --- | --- |
| Trust model | `README.md` §0.2 | §0.2, §6.2 |
| Vocabulary | `README.md` §0.3 | §0.3 |
| `auth_info.parse` cert fields | `03-…md` §3.2 | §3.10 |
| `sshd-agent` critical path (8 steps) | `03-…md` §3.3 | §3.1, §3.10 |
| direction × action → sender matrix | `03-…md` §3.5 | §2.5, §3.6 |
| request marker (`--rsync-path`, base64url) | `03-…md` §3.6 | §3.2 |
| `validate_server_command` (default-deny) | `03-…md` §3.7 | §3.6, §3.7 |
| exec-not-subprocess | `03-…md` §3.8 | §1.4.1, §3.8 |
| error reporting (normative strings) | `03-…md` §3.9 | §3.9 |
| config schema additions (`known_hosts`, `public_key_path`) | `01-…md` §1.4-§1.5 | §4.5 |
| NixOS SSH-CA wiring, server trust | `05-…md` §5.3-§5.7 | §5 |
| `init-ca`, `rotate-approle`, role lockdown | `06-…md` §6.2-§6.4 | §6 |
| `allowed_critical_options="none"` semantics | `06-…md` §6.3 | §0.2, §6.1 |
| VM test (matrix end-to-end) | `skeleton/nixos-test.nix` | §7.4 |

## 8.6 OpenSSH `5af8f3f29` (OpenSSH 10.3) — `~/src/c/openssh-portable`

Grounds the cert-expiry / ControlMaster reasoning in §1.4–§1.5.

| Fact | Location | Used by |
| --- | --- | --- |
| Certificate validity is checked **only** at authentication, never on a live connection | `sshkey.c:2424-2429` (`sshkey_cert_check_authority`), called only from `auth2-pubkey.c:562`, `auth2-pubkeyfile.c:371` | §1.5 |
| A multiplexed session channel performs **no re-auth** (rides the master's auth) | `mux.c` (`mux_master_process_new_session` → `channel_new`, `:462,1072`) | §1.5 |
| `ControlPersist` is an **idle** timeout; an active channel keeps the master alive | `clientloop.c:240-260`, `:1647-1648`; `ssh_config(5)` ControlPersist | §1.4, §1.5 |
| `ExposeAuthInfo`/`SSH_USER_AUTH` written **once per connection** at auth; force-command runs **per session channel** | `session.c:338` (`prepare_auth_info_file`), `:637-645`, `:1137-1142` | §1.4 |
| A new master after a drop re-authenticates → an expired cert fails | `auth2-pubkey.c:562` → `sshkey.c:2428` | §1.5 |
| `ServerAliveInterval`/`ServerAliveCountMax` send keepalives over the encrypted channel and fire during an active-but-stalled transfer (unlike the idle-only `ControlPersist`); `ConnectTimeout` bounds the initial dial | `ssh_config(5)`; `clientloop.c` (`server_alive_check`) | §1.4 |

## 8.7 restic — `~/src/golang/restic`

Grounds the GFS retention model ported by `select_for_retention` (§2.7).

| Fact | Location | Used by |
| --- | --- | --- |
| `ExpirePolicy` (keep last/hourly/daily/weekly/monthly/yearly counts) | `internal/data/snapshot_policy.go:13-28` | §4.3.1 |
| `ApplyPolicy` (sort newest-first; per-bucket period-transition keep) | `internal/data/snapshot_policy.go:189-310` | §2.7 |
| Period buckers `ymd`/`yw`(ISO week)/`ym`/`y` | `internal/data/snapshot_policy.go:121-140` | §2.7, `_period_keys` |
| Test table for the policy | `internal/data/snapshot_policy_test.go` | §7.1.1 |
