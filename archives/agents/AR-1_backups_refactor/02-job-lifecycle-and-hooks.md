<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §2 Job lifecycle, results, and hooks

Normative skeletons: `skeleton/result.py` (`ProcessResult`, `BackupResult`) and
`skeleton/job.py` (`BackupJob` and subclasses). Baseline:
`dump/job.py`, `dump/__init__.py` at destiny-core `63f414d`.

## 2.1 Package layout: unify `dump` and `restore`

Today `dump` and `restore` are separate packages
(`clan_destiny/backups/dump/`, `clan_destiny/backups/restore/`) with duplicated
config-fetch helpers (`dump/__init__.py:23-24`, `restore/__init__.py:13-14`) and
divergent behaviour (`restore` only handles restic-b2,
`restore/__init__.py:37-40`).

**Change.** Collapse both into the `backups` package. The shared machinery —
`ProcessResult`, `BackupResult`, `BackupJob` and its subclasses, the
status-email sender, and the `dump`/`restore` command bodies — lives directly
under `clan_destiny.backups`:

```
clan_destiny/backups/
  __init__.py
  __main__.py        CLI wiring (§4.1)
  config.py          §1
  result.py          ProcessResult, BackupResult (§2.2)        NEW module
  job.py             BackupAction, BackupJob, RsyncBackupJob,   was dump/job.py
                     ResticB2BackupJob (§2.3-2.6)
  rsync.py           RsyncCommands + server-argv validation     was dump/rsync.py (§3)
  ssh_ca.py          §4.3
  email.py           _send_status_email (§2.7)                  was in dump/__init__.py
  commands/          one module per CLI command, or a single cli.py
  sshd_agent/        auth_info.py + command.py (§3)
  utils.py           is_mounted, make_tmp_dir (unchanged)
```

The `dump/` and `restore/` packages are deleted. `is_mounted` stays in
`utils.py` and keeps being used by both sides (§2.6, §3.4); only the
`dump is-mounted` **CLI command** (`dump/__init__.py:32-36`) is removed (§4.1).

Module names above are a recommendation; the class names, method signatures, and
the `BackupAction` enum are normative.

## 2.2 `ProcessResult` extracted from `BackupResult`

`BackupResult` currently owns one subprocess's stdout/stderr capture plumbing
(`job.py:19-52`): the gzip-into-tempfile machinery and a single `return_code`.
A job now runs up to three subprocesses (pre-hook, the transfer, post-hook), each
needing its own captured streams and return code.

**Change.** Factor the per-process state into `ProcessResult`:

- `returncode: int | None`
- `stdout_fname: Path`, `stderr_fname: Path` (gzipped capture files)
- the `_call_gzip` / `tmp_capture_files` context manager (moved verbatim from
  `job.py:30-52`), parameterised by a filename stem so three results can coexist
  in one tmp dir (`run-stdout.gz`, `pre-hook-stdout.gz`, …).

`BackupResult` becomes an aggregate over the lifecycle of one job:

- `run: ProcessResult` — the rsync/restic transfer.
- `pre_hook: ProcessResult | None`
- `post_hook: ProcessResult | None`
- `log: list[str]` — the human-readable event log (unchanged role).

`BackupResult.return_code` becomes a derived property: the first non-zero among
`pre_hook`, `run`, `post_hook`, else `0` (a failed hook fails the job). The
status-email sender (§2.7) attaches every present `ProcessResult`'s capture
files, not just one pair. See `skeleton/result.py`.

## 2.3 `BackupAction`

Add an enum **to `config.py`**, next to `BackupType`/`BackupDirection`:

```python
class BackupAction(enum.Enum):
    DUMP = "dump"
    RESTORE = "restore"
```

It lives in `config.py` (a leaf module that imports neither `job` nor `rsync`)
rather than `job.py` so that **both** `job.py` and `rsync.py` can import it
without creating a `job`↔`rsync` import cycle (`job` imports `RsyncCommands`;
`rsync` needs `BackupAction`). `job.py` re-exports it
(`BackupAction = config.BackupAction`) for convenience. It parameterises the
single generic implementation (§2.4) and appears in the hook env
(`CLAN_DESTINY_BACKUPS_ACTION`, §2.5) and the `sshd-agent` request (§3.2).

## 2.4 `BackupJob` is the spine; `dump`/`restore` share one implementation

`BackupJob.run` (`job.py:104-105`) is replaced. The class gains RAII and a
generic action runner.

### 2.4.1 RAII (`__enter__`/`__exit__`)

`BackupJob` no longer receives a `tmp_dir` argument it stores publicly
(`job.py:56-64`). Instead:

- The constructor takes its configuration but **not** a tmp dir; it sets
  `self._tmp_dir: Path | None = None` and `self._result: BackupResult | None =
  None`.
- `__enter__` creates the temporary directory (resolved with
  `Path.resolve(strict=True)` so later `is_relative_to` checks are sound, §2.5),
  assigns `self._tmp_dir` and `self._result = BackupResult(...)`, and returns
  `self`.
- `__exit__` removes the temporary directory and **invalidates** the instance:
  set `self._tmp_dir = None` (and an explicit `self._invalidated = True`). A
  second `__enter__`, or any `dump`/`restore` call after exit, raises
  `RuntimeError("BackupJob already used")`. The instance is single-use; do not
  reset-and-reuse.

Ephemeral secret material (SSH certificates, §4.3) is created under `/run`
(tmpfs), never under the job tmp dir, and has its own RAII (the `issue_cert`
context manager). The job tmp dir holds only capture files and rendered scripts.

Callers use the context manager:

```python
with BackupJob.from_name_and_config(name, cfg) as job:
    result = job.dump()   # or job.restore()
```

`from_name_and_config` (`job.py:66-102`) loses its `tmp_dir` parameter and keeps
its dispatch on `job.type`; the per-subclass constructors lose `tmp_dir` too.

### 2.4.2 One generic runner

`dump()` and `restore()` are thin wrappers over a single private method
parameterised by `BackupAction`. The design sketch duplicated `dump`; do **not**
duplicate. The generic method handles the pre-hook → transfer → post-hook
sequence and the `local_path` resolution; the direction × action branching that
distinguishes the four transfer shapes lives in the subclass transfer methods
(`_dump`/`_restore`, which an rsync job implements by choosing sender/receiver
per §3.5).

```python
def dump(self) -> BackupResult:    return self._run(BackupAction.DUMP)
def restore(self) -> BackupResult: return self._run(BackupAction.RESTORE)

def _run(self, action: BackupAction) -> BackupResult: ...
```

`_dump(local_path)` / `_restore(local_path)` remain the subclass extension
points (abstract on `BackupJob`, `NotImplementedError`). See `skeleton/job.py`
for the full `_run`, including the `local_path` resolution and hook ordering.

## 2.5 Hook protocol

A hook is the program at `pre_dump_command` / `post_dump_command` /
`pre_restore_command` / `post_restore_command` (§1.3). Hooks run on `local_host`
and only on push jobs (§1.3). They are invoked with this environment, in
addition to the inherited environment:

| Variable | Value |
| --- | --- |
| `CLAN_DESTINY_BACKUPS_JOB` | the job name |
| `CLAN_DESTINY_BACKUPS_ACTION` | `dump` or `restore` |
| `CLAN_DESTINY_BACKUPS_LOCAL_PATH` | the path actually transferred (see note) |
| `CLAN_DESTINY_BACKUPS_TMP_DIR` | `self._tmp_dir` |
| `CLAN_DESTINY_BACKUPS_RUN_STATUS` | `ok` or `failed` — **post-hooks only** |

`CLAN_DESTINY_BACKUPS_LOCAL_PATH` is the configured `local_path` for a
**pre**-hook (resolution has not happened yet — the pre-hook is itself what may
override the path, §2.5.1), and the **resolved** transfer path for a
**post**-hook (the configured `local_path`, or the pre-hook's override per
§2.5.1). The runner therefore threads the resolved `local_path` into the
post-hook — `_run_post_hook(action, command, local_path, ok)` and
`_hook_env(action, local_path, …)` in `skeleton/job.py` both take it as a
parameter — so a cleanup post-hook acts on what was actually dumped/restored
rather than on a path the transfer never touched.

### 2.5.1 Pre-hook stdout contract and path resolution

A pre-hook **may** print, on stdout, the path to dump/restore instead of the
configured `local_path` (e.g. a staging file produced by `pg_dump` under
`TMP_DIR`). The runner:

1. Runs the pre-hook capturing stdout/stderr into `result.pre_hook`.
2. If `result.pre_hook.returncode != 0` → log and abort the job (return the
   `BackupResult`; do not transfer).
3. Reads the pre-hook's captured stdout, strips surrounding whitespace.
   - Empty → the configured `local_path` is used unchanged.
   - Non-empty → the printed path is the new transfer root. Resolve it with
     `Path.resolve(strict=True)`; an `OSError` is a job failure. The resolved
     path **must** be inside the configured `local_path` **or** strictly inside
     `self._tmp_dir` (and not equal to `self._tmp_dir` itself). Otherwise fail
     the job. This containment check (transcribed from the design sketch) stops a
     buggy hook from redirecting a transfer to an arbitrary location.
4. Calls `_dump`/`_restore` with the resolved path.

### 2.5.2 Post-hook

If a post-hook is configured, run it after the transfer with
`CLAN_DESTINY_BACKUPS_RUN_STATUS` set to `ok` or `failed` per the transfer's
return code, capturing into `result.post_hook`. A failed post-hook fails the job
(§2.2).

### 2.5.3 Exit-code translation

Hook subprocess launch failures are translated to conventional shell codes so
the email and logs read sensibly: `FileNotFoundError` → `returncode = 127`,
`PermissionError` (or `OSError` with `errno.EACCES`) → `returncode = 126`. Any
other launch `OSError` → `127`. This mirrors how a shell reports
"command not found" / "not executable".

## 2.6 The `dump`/`restore` orchestrator (replaces `dump.run`)

The fleet-level loop (`dump/__init__.py:107-171`) moves to a shared function
driven by `BackupAction` and an optional job filter (`--job`, repeatable, §4.1):

1. Determine the local fqdn from `cfg.fqdn` (not `socket.getfqdn()`).
2. Select jobs: those with `local_host == cfg.fqdn`, intersected with the
   `--job` set if any were given. An unknown `--job` name is a hard error.
3. For each selected job: check `utils.check_path_health(job.local_path)`; if
   the result is not `PathHealth.OK`, email a FAILED status — reporting whether
   the path is missing or its filesystem is unmounted — and continue.
4. `with BackupJob.from_name_and_config(name, cfg) as job:` run
   `job.dump()`/`job.restore()`, email the status with all capture files
   attached (§2.7).
5. Log the success/total tally.

`restore` uses the same loop with `BackupAction.RESTORE`; the per-type restore
behaviour (rsync reverse-direction transfer; restic `restore … latest`) lives in
the subclasses' `_restore`. The old standalone `restore` command's restic-only
limitation and its separate `--dest-path` handling
(`restore/__init__.py:17-81`) are folded into `ResticB2BackupJob._restore`; a
restore destination override, if kept, becomes a `--dest-path` option threaded
into `_restore` (optional; the default restore target is the job's natural path
as today).

## 2.7 Status email

`_send_status_email` (`dump/__init__.py:45-104`) moves to `email.py` essentially
unchanged, with one adjustment: it accepts the `BackupResult` and attaches the
gzipped capture files of **every** present `ProcessResult` (`pre_hook`, `run`,
`post_hook`), naming each attachment after its stem (`pre-hook-stderr.gz`, …).
The `BackupResult.log` continues to provide the execution-log body. Both
`dump`/`restore` and the `interactive` scripts (§4.4) keep using it.
