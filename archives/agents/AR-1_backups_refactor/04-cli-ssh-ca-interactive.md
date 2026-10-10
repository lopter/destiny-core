<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §4 CLI, `ssh_ca.Client`, and the interactive commands

Baselines: `__main__.py`, `ssh_ca.py`, `interactive.py` at destiny-core
`63f414d`.

## 4.1 Command tree

The `main` group (`__main__.py:18-34`) keeps its single global option
`-c/--config-path` (default `/etc/clan-destiny-backups.json`,
`exists=True, dir_okay=False`). For `validate-config`, `ctx.obj` stays the raw
path (lazy load with error filtering, §4.2); for every other subcommand,
`ctx.obj = config.load(config_path)` (note: `load` no longer takes an fqdn,
§1.2). Final command set:

| Command | Args/opts | Notes |
| --- | --- | --- |
| `dump` | `--job NAME` (multiple) | run dump for local jobs; §2.6 |
| `restore` | `--job NAME` (multiple), `[--dest-path]` | run restore for local jobs; §2.6 |
| `interactive` | `JOB_NAME` | §4.4 |
| `interactive-issue-cert` | `JOB_NAME` | **hidden** (`hidden=True`); §4.5 |
| `validate-config` | `--ignore-missing-paths` | §4.2; `--fqdn` removed |
| `sshd-agent` | envvar-driven | §3.3 |

Removed: the `dump` **group** with `run`/`is-mounted` subcommands
(`dump/__init__.py:27-42`). `dump` and `restore` are now direct commands. The
`is-mounted` CLI command is gone; `utils.is_mounted` stays, wrapped by
`utils.check_path_health` (existence + mount), which §2.6 and §3.3 use. `--job`
is `multiple=True`; with none given, all local jobs run; with
some given, only those (an unknown name is a hard error, exit 1).

`dump` and `restore` bodies are one-liners delegating to the shared orchestrator
(§2.6) with the appropriate `BackupAction`.

## 4.2 `validate-config`

Keep the structure of `__main__.py:37-77` (catch `pydantic.ValidationError`,
group errors by `loc`, honour `--ignore-missing-paths` by dropping
`path_not_file`/`path_not_directory` errors). Remove the `--fqdn` option and the
`socket.getfqdn()` default; the fqdn now comes from the config file (§1.2). Call
`config.load(ctx.obj)`. The NixOS build-time `checkPhase` (§5.3) invokes it
without `--fqdn`.

## 4.3 `ssh_ca.Client.issue_cert`

The client no longer dictates the server command. Changes to `ssh_ca.py`:

- `issue_cert(id, valid_principals=("root",))` — **drop the `command`
  parameter** (`ssh_ca.py:41-46`).
- In the `sign_ssh_key` call (`ssh_ca.py:47-72`), **remove** the
  `critical_options={"force-command": …}` argument entirely. With no
  `critical_options` in the request, the role's `default_critical_options`
  (the fixed `force-command`) is applied, and `allowed_critical_options =
  "none"` rejects any caller-supplied option (grounding and rationale in §6.3).
- Set `ttl="1h"` (was `"1d"`). The cert only needs to be valid at connection
  time; the session continues past expiry. The role caps `max_ttl=24h` (§6.2).
- Keep `cert_type="user"`, `key_id=id`, `valid_principals` (default `("root",)`),
  `mount_point=self._mount_point` (= `ca.engine_path` = `ssh-backups-ca`),
  `signer_role=self._signer_role` (= `sshd-agent`).
- Write the signed certificate under **`/run`** (tmpfs), not the default temp
  dir: `tempfile.NamedTemporaryFile("w", dir="/run", prefix="clan-destiny-backups",
  delete=True)`. RAII (the `contextmanager`) deletes it on exit; keeping secret
  material off persistent storage is the point of the `/run` placement noted in
  the design.

`TLSAdapter` (`ssh_ca.py:95-125`) and AppRole login (`ssh_ca.py:29-33`) are
unchanged. The credentials read from `cfg.ca.role_id_path`/`secret_id_path` are
the shared `backups` AppRole (§6.4).

## 4.4 `interactive JOB_NAME`

Purpose (unchanged spirit of `interactive.py:31-50`): let `root` drive one job
by hand for development. New requirements:

1. Render, into a temp dir, two scripts — `dump.sh` and `restore.sh` — that
   perform the same transfer the program would, but standalone.
2. The scripts must **not** assume tools are on `PATH`. Reference each external
   tool (`rsync`, `ssh`, the `clan-destiny-backups` binary) by an absolute path
   captured at render time from the running package's environment; where a tool
   is not propagated, the script may fall back to
   `nix-shell -p <pkg> --run …`. (The package propagates `rsync`,
   `flake-module.nix:31-36`.)
3. Secrets are issued **just-in-time at script run time**, not at render time, so
   a script run hours later still gets a fresh, valid certificate. Each script:
   - `mktemp -d` a `0700` directory under `/run` and `trap 'rm -rf "$d"'
     EXIT` (RAII for the certificate),
   - calls `clan-destiny-backups -c <config> interactive-issue-cert <job>` to
     mint the certificate into that dir (§4.5),
   - runs `rsync` with `-i <host-private-key> -i <cert>`.
4. Pre/post hooks: the scripts honour overrides via environment variables
   `CLAN_DESTINY_BACKUPS_PRE_HOOK` / `CLAN_DESTINY_BACKUPS_POST_HOOK` (empty =
   the configured hook; `-` = skip), so the operator can substitute or disable a
   hook while iterating. The script exports the same `CLAN_DESTINY_BACKUPS_*`
   env as §2.5 before invoking a hook.

The render step reuses the job model: build the same client rsync argv via
`RsyncCommands.mirror_copy` (§3.6) for `dump.sh`, and the reverse action for
`restore.sh`, substituting the JIT cert path placeholder. After rendering, drop
into a subshell in the dir (`os.execvp(shell, …)`) as today
(`interactive.py:48-50`), printing the same usage banner (keep the `--delete`
warning, `interactive.py:44-47`).

`setup_debug_scripts` (the old `BackupJob.setup_debug_scripts`,
`job.py:110-111,182-211,330-332`) is subsumed by this renderer; remove the
abstract method and the rsync/restic overrides in favour of the interactive
renderer, OR keep a single `render_scripts(self, dest: Path)` method on
`BackupJob` that `interactive` calls. The latter is preferred (keeps per-type
script knowledge in the subclass).

## 4.5 `interactive-issue-cert JOB_NAME` (hidden)

A hidden command (`hidden=True`) the rendered scripts call to mint a certificate
at run time. It:

1. Loads config (via `ctx.obj`), looks up the rsync job `JOB_NAME` (error if
   missing or not rsync).
2. Calls `ssh_ca.Client(cfg.ssh).issue_cert(id=f"interactive-{job}")` (no
   command argument, §4.3).
3. Writes the certificate into the caller-provided run dir and prints its path on
   stdout (a single line), so the shell script can capture it:
   `cert="$(clan-destiny-backups … interactive-issue-cert "$job")"`.

Because `issue_cert` is a context manager that deletes the temp file on exit, the
command must instead **copy** the signed cert to a stable path inside the script's
`/run` dir (passed via an option, e.g. `--out-dir`, default the current dir) and
print that path; the script's own `trap` owns cleanup. Keep the printed output to
exactly the path (no log noise on stdout; logs go to stderr).

This command is "hidden" because it is an implementation detail of the rendered
scripts, not a user-facing verb; it must still be a real, tested entry point
(§7).
