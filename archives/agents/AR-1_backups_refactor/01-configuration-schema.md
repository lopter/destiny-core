<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §1 Configuration schema (`clan_destiny/backups/config.py`)

The normative target is `skeleton/config.py`. This section explains each change
and its rationale. Baseline is `config.py` at destiny-core `63f414d`.

## 1.1 Summary of changes

1. `Config` gains a required `fqdn: str`; `ValidationContext` and the
   `socket.getfqdn()` fallback are deleted; `load()` loses its `fqdn` parameter
   (§1.2).
2. `BackupJob` gains four optional hook fields and a cross-field rule that hooks
   are only valid on push jobs (§1.3).
3. `OpenBao` gains `public_key_path` (the backups CA public key) (§1.4).
4. `SSH` gains `known_hosts: dict[str, str]` (host-public-key → fqdn) (§1.5).
5. `Config.validate_config_requirements` is rewritten to require `ssh` whenever
   this host participates in any rsync job as **client or server**, and to use
   `self.fqdn` (§1.6).

Unchanged: `BaseModel`, `BackupType`, `BackupDirection`, `B2`, `Restic`,
`AbsolutePath`, and the existing `OpenBao` TLS-derivation validator.

## 1.2 `Config.fqdn` replaces `socket.getfqdn()` / `ValidationContext`

Today the local host's fqdn is threaded in three inconsistent ways: a
`--fqdn` CLI option (`__main__.py:38-43`), a `ValidationContext` passed to
`model_validate_json` (`config.py:138-160,184-186`), and a `socket.getfqdn()`
fallback when no context is supplied (`config.py:160`, `dump/__init__.py:42`).
`socket.getfqdn()` is unreliable (it depends on `/etc/hosts` ordering and
reverse DNS) and the whole arrangement exists only to learn one string the NixOS
module already knows exactly.

**Change.** Add a required `fqdn: str` field to `Config`. Delete the
`ValidationContext` class and every `info.context` branch. `load()` becomes:

```python
def load(filename: Path) -> Config:
    return Config.model_validate_json(filename.read_text())
```

The NixOS module writes `fqdn` into the JSON as `"${hostName}.${domain}"`
(§5.3), exactly the value `backups.nix:114` already computes for the build-time
`checkPhase`. Every reader that needed the fqdn now reads `cfg.fqdn`:

- `dump`/`restore` filter jobs by `job.local_host == cfg.fqdn` (§2.6).
- `sshd-agent` compares `cfg.fqdn` to `job.remote_host` (§3.4).
- `validate-config` drops its `--fqdn` option (§4.2).

`socket` is removed from `config.py`'s imports.

## 1.3 `BackupJob` hook fields

Add four optional fields, all `AbsolutePath | None = None`:

- `pre_dump_command`
- `post_dump_command`
- `pre_restore_command`
- `post_restore_command`

Each holds an absolute path to a program (a Nix derivation output, §5.2). They
are `AbsolutePath` (a validated `str`, `config.py:97-103`), **not**
`pydantic.FilePath`: a hook path need not exist in the build sandbox, so this
keeps build-time `validate-config` green without relying on
`--ignore-missing-paths` (which only filters `path_not_file`/`path_not_directory`,
`__main__.py:63-65`).

**Why hooks exist.** You never back up or restore a live database by copying its
files; you run `pg_dump`/`pg_restore` (or equivalent) into/out of a staging path
first. A pre-dump hook produces the artefact to back up; a post-restore hook
re-applies a restored artefact. The hook protocol (env vars, stdout contract) is
§2.5.

**Cross-field rule: hooks are push-only.** A hook runs on `local_host` (§2.5).
For a push job, `local_host` holds the data, so a pre-dump hook there can stage
it. For a pull job, the data lives on `remote_host`, and this design does **not**
run hooks on the remote side (the remote side only ever runs the constrained
`sshd-agent`). Therefore any hook on a non-push job is a configuration error.
Add to `validate_job_requirements`:

```python
if self.direction != BackupDirection.PUSH and any(
    (self.pre_dump_command, self.post_dump_command,
     self.pre_restore_command, self.post_restore_command)
):
    raise ValueError("hooks are only supported on push jobs")
```

`restic-b2` jobs are always push (`config.py:130-131`), so hooks are available
to them and to rsync-push jobs, never to rsync-pull jobs. The Nix option
descriptions must state this (§5.2).

## 1.4 `OpenBao.public_key_path`

Add `public_key_path: AbsolutePath` to `OpenBao`. It is the on-disk path of the
backups CA's SSH public key — the value of the `ssh-public-key` var in the
`clan-destiny-backups-ca` clan vars generator (§5.4). `sshd-agent` reads it to
pin the certificate's signing CA (§3.3). `AbsolutePath` (not `FilePath`) for the
same build-time reason as §1.3 and because on a pure client this file is still
deployed (§5.5) but we do not want config loading to depend on its presence in
unusual states.

Note the deliberate name reuse: `SSH.public_key_path` (`config.py:80`) is *this
host's* key; `SSH.ca.public_key_path` is the *CA's* key. They are different keys
with parallel names; keep both.

## 1.5 `SSH.known_hosts`

Add `known_hosts: dict[str, str] = pydantic.Field(default_factory=dict)` to
`SSH`. Keys are the **base64 body of an ed25519 public key** (the second
whitespace-separated token of an `ssh-ed25519 AAAA… comment` line); values are
the fqdn that owns that key. `sshd-agent` uses it to turn a presented
certificate's embedded host key into the caller's fqdn (§3.3).

The key format is chosen so the lookup is a plain dict hit:
`auth_info.parse()` (§3.2) returns `base64(string("ssh-ed25519") || string(pk))`,
which is exactly that second token. The NixOS module builds the inverse map from
`config.clan-destiny.typed-tags.knownHosts` (§5.6); both sides agree on the
encoding because both encode the SSH wire format of the key (RFC 4253 §6.6).

## 1.6 `Config.validate_config_requirements` rewrite

Two problems with the current validator (`config.py:147-181`): it depends on the
deleted `ValidationContext`, and it requires `ssh` config only when there is a
**local** rsync job (`job.local_host == local_host`). The second is wrong for the
new design: a host that is only ever a rsync `remote_host` (a pure backup server)
runs `sshd-agent`, which needs `ssh.known_hosts` and `ssh.ca.public_key_path`,
yet has no local rsync job — so the old rule would let `ssh` be `None` and
`sshd-agent` would crash.

**New rule.** Using `self.fqdn`:

- Require `restic` when any `restic-b2` job has `local_host == self.fqdn`.
- Require `ssh` when any `rsync` job has `local_host == self.fqdn` **or**
  `remote_host == self.fqdn`.

See `skeleton/config.py` for the exact loop. This closes the long-standing gap
where the generated JSON carried no `ssh`/OpenBao block at all (the old
`backups.nix` emitted only `jobsByName` + `restic`); §5.3 now always emits the
`ssh` block on participating hosts.

## 1.7 Field/JSON/Nix correspondence (new fields)

| Python (`config.py`) | JSON key | Nix option (§5) |
| --- | --- | --- |
| `Config.fqdn` | `fqdn` | derived: `"${hostName}.${domain}"` |
| `BackupJob.pre_dump_command` | `preDumpCommand` | `jobsByName.<n>.preDumpCommand` |
| `BackupJob.post_dump_command` | `postDumpCommand` | `jobsByName.<n>.postDumpCommand` |
| `BackupJob.pre_restore_command` | `preRestoreCommand` | `jobsByName.<n>.preRestoreCommand` |
| `BackupJob.post_restore_command` | `postRestoreCommand` | `jobsByName.<n>.postRestoreCommand` |
| `OpenBao.public_key_path` | `publicKeyPath` (under `ssh.ca`) | `caPublicKeyPath` (= `TrustedUserCAKeys`) |
| `SSH.known_hosts` | `knownHosts` | built from `typed-tags.knownHosts` |
