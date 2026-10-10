<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# clan-destiny-backups refactor — implementation vs spec

Review of the 2026-06-13 backups refactor against the authoritative spec
(`~/archives/claude/clan-destiny/archives/2026-06-13_backups_refactor_specification_v1/`,
README §0 + §1–§8 + `skeleton/`). Commits reviewed:

- **@destiny-core** (`~/projs/destiny-core/wip`): `9164b89` (§1–§4), `b4894b9`
  (§7 tests + VM test), `1b56732` (§6 toolbelt). Baseline `63f414d`.
- **@clan-destiny** (`~/projs/clan-destiny/wip`): `97f0a1d`
  (`library/nix/nixosModules/backups.nix`). Baseline `05d3f72`.
- **@destiny-config** (`~/projs/destiny-config`): `cc893a0`
  (companion module §5.8 doc). Baseline `08aca12`.

Bottom line: the implementation is faithful and high quality. The §3 security
core matches the normative skeletons exactly. Review surfaced **one blocker**
(clan: stale CLI verb in the production systemd unit) and **one should-fix**
(core: the interactive rsync scripts couldn't expand the JIT cert path). Both
were routed to their owners, **fixed (clan `59c4acc`, core `133b1ef`), and
re-verified green** before this report was finalized. No blocker or should-fix
remains. This report records the as-found state and the adjudication of every
deviation.

---

## (a) Confirmed-sound deviations (kept, with rationale)

Each self-reported deviation was verified to be real and judged sound +
necessary rather than reverted.

### @destiny-core

1. **`validate_server_command` allowlists `--stats`** (`rsync.py` `_LONG_NOARG`).
   The client base (`_make_base`) always emits `--stats`; rsync forwards it to
   the server. It is a no-arg behaviour flag carrying no path and cannot change
   rsync's mode — exactly the §3.7 rule-4 class. Not named in the prose (which
   didn't anticipate the client emitting it); allowing it is required for any
   real transfer to validate. **Sound + necessary** (VM-test-caught). The
   default-deny posture is preserved.
2. **`_transfer` re-appends a trailing slash** when the configured `local_path`
   ended with `/` and no pre-hook override is in effect (`job.py`
   `RsyncBackupJob._transfer`). `Path()` strips the trailing slash, but rsync's
   "copy the *contents* of this dir" semantics depend on it; without the
   re-append a push-dump nests data under a `source/` subdir. **Sound +
   necessary** (VM-test-caught). Known limitation recorded in §(c).
3. **`_log_failure` sets `run.returncode = 1`** when it is still `None`
   (`job.py`). A logged abort (containment-rejected or unresolvable pre-hook
   path) must actually *fail* the job; the skeleton's `return_code` would
   otherwise report `0` for an abort that never set a code. Only set when the
   run stage hasn't recorded a real code, so a genuine subprocess code is never
   masked. **Sound + necessary** correctness fix; covered by
   `test_pre_hook_path_escape_is_rejected`.
4. **`email._attach_capture` tolerates a missing capture file** (`email.py`).
   A stage that never ran (e.g. the transfer, when a pre-hook aborted) has no
   gzip file; the attach silently skips it instead of raising. **Sound**;
   covered by `test_email_tolerates_missing_capture_files`.
5. **`ssh_ca` honours `CLAN_DESTINY_BACKUPS_RUNDIR`** for the cert dir, defaulting
   to `/run` (§4.3). Lets non-root pytest target a writable tmpfs; production
   never sets it and gets `/run`. **Sound + necessary** (the suite runs as a
   normal user); the secret-material-off-persistent-storage property holds in
   prod.
6. **conftest `signer_role` also depends on `openbao_ssh_ca`** (engine mounted
   before the role under that mount is written). The skeleton depended only on
   `bao_dev`; this is a genuine fixture-ordering correctness fix. **Sound.**
7. **e2e test rsh hardening** (`test_sshd_agent.py`): `-F none`,
   `StrictHostKeyChecking=no`, `UserKnownHostsFile=/dev/null`, `SendEnv=PYTHONPATH`
   for the loopback sshd under pytest. Matches the skeleton's own "pre-seed
   known_hosts or wrap ssh" note; PYTHONPATH forwarding is needed so the forced
   `clan-destiny-backups sshd-agent` on the server can import the package
   (`sshd_config.in` has `AcceptEnv PYTHONPATH`). **Sound + necessary.**
8. **Pre-existing `utils.utils.pass_store` typo fixed** in `vault.py`
   `rotate-ca-cert` → `utils.pass_store`; and `openssh` propagated in the
   toolbelt flake for `init-ca`'s `ssh-keygen`. The typo was a real latent bug
   (`utils.utils` does not exist) that would crash `rotate-ca-cert`. **Sound +
   necessary.**
9. **Added `test_job_hooks.py` + `test_orchestrator_email.py`** beyond the §7
   skeletons. They cover the hook lifecycle (containment escape, exit-code
   translation 126/127, post-hook RUN_STATUS, single-use RAII) and the
   orchestrator job-selection + email fallback — exactly the security-relevant
   negative paths. **Sound; strictly additive.**
10. **`init-ca` generates the CA keypair on the user runtime tmpfs, not
    `/run`** (`toolbelt/commands/backups.py` `_user_runtime_dir`). §6.2 step 1
    literally said `dir="/run"`, but that assumed a root context; `init-ca` is
    operator-run (non-root — uses the operator's `pass` + bao token) and `/run`
    is root-only-writable, so `mkdtemp(dir="/run")` raised `PermissionError`.
    The resolver picks the first existing+writable of `XDG_RUNTIME_DIR`,
    `/run/user/$uid`, then `/run` (only when root), else a clear
    `ClickException`. The "private key never touches persistent storage" intent
    holds (`/run/user/$uid` is a mode-700 user-owned tmpfs). **Sound +
    necessary** (spec error; re-validated end-to-end as a non-root user).
11. **restic-b2 password requirement is fqdn-aware, not intrinsic per-job**
    (`config.py`). §1.3 framed "a password file is required for restic-b2
    jobs" as a per-job rule, but `jobsByName` is fleet-wide and the B2
    password is the owning host's per-machine secret — so a host that does
    not own a B2 job still carries it (without a password) and
    `clan machines update` failed validation on it (e.g. wintermute carrying
    ashpool's B2 jobs). Moved the check out of `BackupJob.validate_job_requirements`
    (which can't see the fqdn) into `Config.validate_config_requirements`,
    gated on `local_host == self.fqdn` like the `restic`/`ssh` blocks (§1.6);
    the error now names the job. Strict where it matters (the owning host
    still requires a password), relaxed where it doesn't. **Sound +
    necessary** (real `clan machines update` failure; both sides covered by
    new tests + verified against the committed binary).

### @clan-destiny

1. **Emits `authApprolePath = "approle"` and OMITS `tlsServerName`** (follows the
   §5.3 prose: the Python model derives `tls_server_name` from `addr`). The test
   skeleton hardcoded `tlsServerName`, but §5.3 explicitly says it "may be
   omitted". **Sound** (prose wins on behaviour); verified the generated JSON
   loads and `validate-config` passes.
2. **`ca.addr` has no trailing slash**, built as
   `"https://${vaultFqdn}:${toString ports.vault}"` per §5.3. **Sound.**
3. **`jobName` → `_jobName`** in one `filterAttrs` lambda to keep `deadnix --fail`
   clean. **Sound** cosmetic.
4. **Dropped the §5.2 Nix "hooks-only-on-push" assertion** (clan-destiny
   `4cec720`, post-implementation). §5.2 specified a build-time Nix assertion
   mirroring the rule that hooks are only valid on push jobs. It was the *only*
   Python job-config rule duplicated in Nix, and it duplicated
   `config.py:validate_job_requirements`, which enforces hooks-push-only at
   runtime **and** at build time (the JSON derivation's checkPhase runs
   `validate-config`). Removing it keeps the Python validator the single source
   of truth and avoids drift. The Nix-only invariants the Python validator
   cannot see — `knownHosts` pubkey-uniqueness and `PermitRootLogin` — are
   **retained**. **Sound** (no loss of enforcement; the assertion was
   redundant).

### @destiny-config

- `cc893a0` adds only the §5.8 push-only-hooks doc comment; no functional change
  (no rsync jobs exist yet). **Correct per spec.**

---

## (b) Changes I required (and why) — both RESOLVED + re-verified

### BLOCKER (RESOLVED, clan `59c4acc`) — systemd unit used the removed `dump run` verb

As found, `library/nix/nixosModules/backups.nix:325` was:

```nix
ExecStart = "${destiny-core'.backups}/bin/clan-destiny-backups dump run";
```

§4.1 removed the `dump` command *group* (and its `run`/`is-mounted`
subcommands); `dump` is now a direct command taking only `--job` (repeatable).
`clan-destiny-backups dump run` was rejected by the new click CLI — verified
empirically:

```
exit_code: 2
Error: Got unexpected extra argument (run)
```

So `clan-destiny-backups.service` (driven by the 12h/1d timer) would have failed
on every scheduled run. The NixOS VM test did not catch this because it invokes
`clan-destiny-backups dump --job <name>` directly and never exercises the
systemd unit. **Fix applied:** `ExecStart = "… clan-destiny-backups dump"` (bare
`dump` runs all local jobs — the §2.6/§4.1 replacement for `dump run`).
**Re-verified:** bare `dump` exits 0 ("No backups configured"); the ashpool
config JSON still builds and the `validate-config` checkPhase passes;
nixfmt + deadnix still clean.

### SHOULD-FIX (RESOLVED, core `133b1ef` fixup) — interactive rsync scripts couldn't expand `$CERT`

As found, `clan_destiny/backups/job.py`
`RsyncBackupJob._render_one_script` built the rendered `dump.sh`/`restore.sh`
rsync line via `mirror_copy(..., Path("$CERT"), ...)`. `mirror_copy` →
`_make_base` runs every identity file through `shlex.quote`, so the placeholder
became `-i '$CERT'` (single-quoted). A POSIX shell does **not** expand a
single-quoted `$CERT`, so the rendered rsync would look for an identity file
literally named `$CERT` and fail — the script minted a JIT cert into `"$d"` but
then never used it. Verified the original rendered output (`-i '$CERT'`) and the
shell behaviour (`sh -c "echo -i '$CERT'"` → `-i $CERT`, no expansion).

Scope was the `interactive` developer command for rsync jobs only (§4.4);
production dump/restore and the sshd-agent path pass real cert paths and were
unaffected. No test executed a rendered rsync `dump.sh`/`restore.sh`, which is
why it slipped through. **Fix applied:** render with the metachar-free sentinel
`__CERT__` (`shlex.quote("__CERT__") == "__CERT__"`, stays bare) and
`.replace("__CERT__", '"$CERT"')` on the joined command, so the real host-key
path keeps its quoting and `$CERT` is double-quoted (expandable, space-safe). A
regression test was added (`tests/test_interactive.py::test_rendered_dump_uses_expandable_cert`).
**Re-verified:** the rendered line is now `-i /etc/ssh/host_key -i "$CERT"`;
mypy clean; pytest 73/73.

---

## (c) Residual known limitations (accepted, not bugs)

- **Pre-hook trailing-slash intent** (core deviation 2): the pre-hook stdout is
  `.strip()`-ed, so a pre-hook that overrides the transfer path cannot express
  a trailing-slash ("copy contents") intent — only the *configured* `local_path`
  preserves its trailing slash. Acceptable: overrides target a staging dir whose
  contents-vs-dir semantics the hook controls by what it prints; documented in
  the code comment.
- **Known-but-non-local `--job`** is silently skipped (not an error). §2.6 only
  mandates a hard error for *unknown* names; a job that exists but isn't local
  to this host is simply not run. Matches the spec wording; covered by
  `test_select_filter_excludes_non_local`.
- **@destiny-config companion module is not nixfmt-formatted.** Pre-existing at
  baseline `08aca12` (the `let` block uses 4-space indent); `cc893a0` only added
  a doc comment and did not touch it. Out of scope for this refactor; left as-is.
- **No production host emits an `ssh` block yet.** destiny-config defines only
  B2 jobs (§5.8), so `participatesInRsync` is false everywhere in prod today;
  the `ssh` block + CA trust are exercised only by the NixOS VM test (which is
  green). This is by design — the first real rsync job will turn it on.

---

## (d) Independent validation results (verbatim)

Re-run inside the project devShells (`nix develop .#backups`, `.#toolbelt`) and
via `nix build`, not ad-hoc nix-shells.

**mypy — `clan_destiny/backups` (backups devShell):**
```
Success: no issues found in 14 source files
```

**mypy — `toolbelt` (toolbelt devShell):**
```
toolbelt/commands/forms/blueshield_ca.py:14: error: Skipping analyzing "weasyprint": module is installed, but missing library stubs or py.typed marker  [import-untyped]
toolbelt/commands/pentosaurus.py:8: error: Skipping analyzing "ovh": module is installed, but missing library stubs or py.typed marker  [import-untyped]
toolbelt/commands/cryptsetup.py:41: error: Argument 2 to "set" has incompatible type "bytes"; expected "str"  [arg-type]
Found 3 errors in 3 files (checked 19 source files)
```
All 3 are out of scope: two are pre-existing missing third-party stubs
(`weasyprint`, `ovh`); the third is in `cryptsetup.py`, the user's pre-existing
untracked file (not part of this work). `backups.py` and `vault.py` (the files
this refactor changed) are clean.

**pytest — `tests/` (backups devShell, real bao + real sshd):**
```
73 passed in 5.90s
```
(71 at first pass; 73 after the core `133b1ef` fixup added
`tests/test_interactive.py`.)

**`nix build .#toolbelt`** — exit 0. Packaged policies present in the build
output:
```
buildbot-workers.hcl  certbot.hcl  nginx.hcl  ssh-backups-signer.hcl
starrs-gate.hcl  vault-snapshooter.hcl  __init__.py
```
(confirms `importlib.resources` will resolve `ssh-backups-signer.hcl` at runtime).

**`nix build .#checks.x86_64-linux.rsync-dump-restore`** (the VM test) — exit 0,
produced `…-vm-test-run-rsync-dump-restore`. The factored `nixos-test.nix` is
functionally identical to `skeleton/nixos-test.nix` (only nixfmt reflow +
comment wrapping differ); it runs all four §3.5 matrix cells
(dump×{push,pull}, restore×{push,pull}) plus the negative path-escape subtest.
A failing `subtest`/`assert` aborts the derivation, so green == all passed.

**@clan-destiny config build** —
`nix build .#nixosConfigurations.nsrv-sfo-ashpool.config.environment.etc."clan-destiny-backups.json".source`
— exit 0. The generated JSON validates at build time (the `validate-config
--ignore-missing-paths` checkPhase). ashpool is a pure-B2 host, so the JSON
correctly has `fqdn` + `jobsByName` + `restic` and **no** `ssh` block
(`participatesInRsync` is false) — confirming the §5.5 gating.

**nixfmt + deadnix — @clan-destiny `backups.nix`:** both exit 0 (clean).

**Test-tree hygiene (§7.7):** `result.py` is git-tracked (the global
`~/.config/git/ignore` `result*` pattern is shadowed by force-tracking); no
`__pycache__` or `.mypy_cache` is committed (all gitignored); no `breakpoint()`
leftovers; the only `config_v2`/`config_v3` references live inside the
gitignored `.mypy_cache/3.13/` detritus, not in any tracked source.

---

## Security-core conformance (the part that matters most)

- **§3.3 eight-step ordering** in `sshd_agent/command.py` is exact: parse cert →
  pin CA → identify caller → decode request → job ownership (owner +
  this-host-is-remote + is-rsync) → mount check → validate argv → `execvp`. CA
  pin and host-key checks precede request decode and filesystem access.
- **`validate_server_command`** (`rsync.py`) is default-deny and matches the
  skeleton: `argv[0] == "--server"`; `--sender` only immediately after
  `--server` and its presence `== server_has_sender(action, direction)`
  (§3.5 matrix); exactly one short cluster via the build-/negotiation-tolerant
  regex; long options restricted to the no-arg + numeric-arg allowlists;
  trailing positionals pinned to exactly `. <remote_path>` where the path equals
  the *job's* `remote_path`. Everything else rejected.
- **`auth_info.parse`** extracts field 3 (host key, with the 32-byte ed25519
  check) and field 13 (CA key), returns both as authorized-keys bodies; iterates
  `SSH_USER_AUTH` lines; non-ed25519 type raises `InvalidAuthInfo`. The CA pin
  compares the parsed `ca_key` to the second whitespace token of
  `ca.public_key_path`.
- **§6.3 role lockdown** — `default_critical_options.force-command` +
  `allowed_critical_options = "none"` + `default_extensions = {}` +
  `allowed_extensions = ""` are set identically in all three places: toolbelt
  `init-ca` (`backups.py`), the pytest `signer_role` fixture, and the VM-test
  role. The client sends no `critical_options` (`ssh_ca.issue_cert`), so the role
  default applies and any override is rejected. `test_client_cannot_override_force_command`
  proves the rejection end-to-end against real OpenBao.
- **Error strings** are byte-for-byte per §3.3/§3.6/§3.9 (the unit tests assert
  the exact substrings).
