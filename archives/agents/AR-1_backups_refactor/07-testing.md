<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §7 Tests

Two suites exist and are extended: the pytest suite under
`@destiny-core//library/python/backups/tests/` and the NixOS VM test
`checks.rsync-dump-restore` (`flake-module.nix:45-391`). Prefer integration
tests; use `dobles` (with `expect`) and carefully shaped pytest fixtures to test
the error branches that are impractical to provoke end-to-end (mainly
`sshd-agent`), without duplicating test bodies.

## 7.0 Test skeletons

Normative test skeletons accompany this section:

| File | Layer | Runnable as-is? |
| --- | --- | --- |
| `skeleton/tests/conftest.py` | real `bao`+`sshd` fixtures, split `signer_role` (§7.2) | skeleton (unchanged plumbing referenced by baseline line) |
| `skeleton/tests/test_config.py` | pure unit, schema rules (§1, §7.5) | yes |
| `skeleton/tests/test_rsync.py` | pure unit, matrix + marker + validator (§3, §7.5) | yes |
| `skeleton/tests/test_auth_info.py` | unit, real `ssh-keygen` cert (§3.2, §7.5) | yes (needs `ssh-keygen`) |
| `skeleton/tests/test_ssh_ca.py` | integration, real OpenBao (§7.3) | yes (needs `bao`) |
| `skeleton/tests/test_sshd_agent.py` | `dobles`+`CliRunner` error branches + e2e skeleton (§7.4) | error branches yes; e2e is a skeleton |
| `skeleton/nixos-test.nix` | NixOS VM test (§7.6) | skeleton |

The pure-unit files (`test_config`, `test_rsync`) and the `dobles` error-branch
tests in `test_sshd_agent` are written to run unchanged once the implementation
modules exist; the integration/`conftest`/NixOS files reference the baseline for
unchanged scaffolding and mark the load-bearing new wiring in full.

## 7.1 `dobles` house style (follow this)

`dobles` is added as a `nativeCheckInputs` dep (§7.6). Model new tests on the
in-tree `@destiny-config` usage (`08aca12`), which is exclusively `expect(...)` +
`InstanceDouble('dotted.path')` + module-level method stubbing, wired through
fixtures — no `allow`, `ClassDouble`, `patch`, or `no_builtin_verification`. Key
idioms, verbatim from that repo:

- Stub a real module function, assert exact args, return canned value, once
  (`vanguard-analyzer/tests/test_parse_pdf_statement.py:294-297`):
  ```python
  dobles.expect(subprocess).check_output.with_args(
      ["pdftotext", "-layout", str(fake_pdf), "-"], text=True,
  ).and_return(vanguard_custom_report_text).once()
  ```
- Verified stand-in for a class, chained stubs, side-effecting return, and
  patching a constructor on an imported module
  (`rental-manager/tests/test_rent_receipt.py:186-225`):
  ```python
  template_double = InstanceDouble("string.Template")
  expect(template_double).substitute.and_return(SUBSTITUTED_HTML).once()
  expect(rent_receipt)._load_template.and_return(template_double).once()
  smtp_double = InstanceDouble("smtplib.SMTP")
  expect(smtplib).SMTP.and_return(smtp_double).once()
  ```
- Custom argument matching and fixture-as-double-factory returning a dict
  (`rental-manager/tests/conftest.py:240-266`):
  ```python
  expect(weasyprint).HTML.with_args_validator(check_weasyprint_string)...
  ```

`dobles` verifies expectations and tears down at the end of each test via its own
pytest plugin (`dobles/pytest_plugin.py`); do **not** add manual `verify()`/
`teardown()` hooks. Annotate fixtures and tests (the `@destiny-config` originals
are untyped; the new code is fully typed, §0.4).

## 7.2 Keep the integration harness, adapt the OpenBao role

`tests/conftest.py` spins a real `bao server -dev` (scraping its listener from
stderr, `conftest.py:89-115`), provisions the SSH engine/role/AppRole/policy
(`conftest.py:118-181`), generates real ed25519 keypairs (`conftest.py:36-66`),
and starts a real `sshd -D` from `sshd_config.in` (`conftest.py:239-301`). Keep
all of it. Two role-related changes track the lockdown:

1. The role created in the `openbao_ssh_ca` fixture (`conftest.py:128-143`) must
   become the locked-down `sshd-agent` shape (§6.2 step 6): set
   `default_critical_options = {"force-command": <forced cmd>}` and
   `allowed_critical_options = "none"` (the fixture currently uses
   `default_critical_options = {}` and `allowed_critical_options =
   "force-command"`, `conftest.py:138-139` — the pre-refactor permissive role).
2. The forced command in tests cannot be the production
   `/run/current-system/sw/bin/clan-destiny-backups sshd-agent` (no NixOS system
   profile under pytest). It must be the dev shim plus the test config:
   `"<.../bin/clan-destiny-backups> -c <test config> sshd-agent"`. Because the
   forced command references the per-test config path, create the role **after**
   the test config exists: introduce a `signer_role` fixture that depends on the
   running `bao` address, the dev CLI path, and the test config fixture, and
   writes the role with the correct `default_critical_options`. The
   `openbao_ssh_ca` fixture stops creating the role; it only mounts the engine,
   imports the CA, and sets up the AppRole/policy. `backup_signer_policy.hcl`
   (`tests/backup_signer_policy.hcl`) is renamed/retargeted to
   `ssh-backups-ca/sign/sshd-agent` (the role is now `sshd-agent`, not
   `backups-dump`).

`sshd_config.in` already sets `ExposeAuthInfo yes` and `TrustedUserCAKeys`
(`sshd_config.in:7,16`); set `PermitRootLogin` appropriately for the cert test
(it is currently `no`, `sshd_config.in:12`, because the existing tests connect as
the invoking user via `allowed_users = "root,$USER"`, `conftest.py:132`). For the
end-to-end `sshd-agent` test (§7.3) connecting as a cert principal, run sshd with
the principal you actually use; keep using `test_username` as principal to avoid
needing root in CI.

## 7.3 `test_ssh_ca.py` updates

`issue_cert` loses its `command` parameter and no longer sets `force-command`
(§4.3). Update `test_issue_certificate` (`test_ssh_ca.py:6-22`):

- call `ssh_ca_client.issue_cert(key_id, valid_principals=[test_username])` (no
  command);
- the `ssh-keygen -L` assertions keep checking `Key ID`, the ed25519 user
  certificate type, and the principal, but the `force-command` line now reads the
  **role default**, i.e. the dev shim + config + `sshd-agent`
  (`test_ssh_ca.py:22` changes from `force-command rsync --server --sender /data`
  to the forced agent command). Assert it equals the `signer_role` fixture's
  configured command, not a client-chosen string. This test now proves the
  client can no longer influence `force-command`.

Add a negative test: a sign request that *does* pass
`critical_options={"force-command": "..."}` must be **rejected** by OpenBao
(grounding the §6.3 claim end-to-end). Drive it by calling
`hvac …sign_ssh_key(..., critical_options={"force-command": "/bin/sh"})` and
asserting the call fails / returns an error.

## 7.4 `sshd-agent` tests (`test_sshd_agent.py`)

Finish the stub (`test_sshd_agent.py:34-57` currently prints a command and has a
commented-out `breakpoint()`; remove the leftover `breakpoint()` and the WIP
`print`s). Two layers:

### 7.4.1 End-to-end happy path (integration)

Using the real `sshd` + cert (the `sshd_port`, `ssh_ca_client`, `ssh_config`,
`test_config` fixtures already assembled, `test_sshd_agent.py:34-47`): connect
with `ssh -i <host key> -i <cert>` carrying a real rsync `--rsync-path` marker
for a known job, and assert the agent validates and `exec`s `rsync --server`
(e.g. drive an actual tiny rsync pull/push between two temp dirs, or assert the
process reaches the exec by observing rsync's protocol banner). The
`test_config` fixture (`test_sshd_agent.py:9-31`) gains the new required fields:
`fqdn` (set to `socket.getfqdn()` so `cfg.fqdn == job.remote_host` can be made
true for the loopback job), `ssh.known_hosts` (map the test host key body → the
job's `local_host`), and `ssh.ca.public_key_path` (the test CA public key). Note
`Config(...)` now requires `fqdn`; update the fixture's `config.Config(...)`
call (and any other direct `Config(...)` construction) accordingly.

### 7.4.2 Error branches (unit, with `dobles`)

The eight ordered checks in §3.3 are best tested as fast unit tests over the
`sshd_agent` click command using `CliRunner` (click `testing.CliRunner`,
`testing.py:229`) with envvars supplied via `invoke(..., env=...)`, and `dobles`
to shape collaborators so each branch is reached deterministically. Use one
parametrised test with a fixture that builds a baseline "valid" world, and per
case `expect(...)` the one collaborator that should make that branch fire,
asserting the exact error string (§3.3/§3.6, verbatim) on stderr and a non-zero
exit. Concretely:

- Stub `auth_info.parse` per case: `expect(auth_info).parse.and_return(
  CertAuthInfo(host_key=..., ca_key=...))` to exercise the CA-pin and
  known-hosts-miss branches without minting real certs; and
  `expect(auth_info).parse.and_raise(auth_info.InvalidAuthInfo(...))` for the
  ed25519 branch.
- Stub the sshd-agent's sync `_check_path_health` wrapper with
  `expect(command)._check_path_health.and_return(utils.PathHealth.NOT_MOUNTED)`
  (or `.MISSING`) for the endpoint-failure branches. Stubbing the sync wrapper
  sidesteps `dobles`' async wrap of `utils.check_path_health`/`utils.is_mounted`
  (see §0.4 caveat, validate on the chosen interpreter).
- Feed crafted `SSH_ORIGINAL_COMMAND` strings for the decode-failure and the
  rsync-validation branches (the latter is pure: it can also be unit-tested
  directly against `rsync.validate_server_command`, §7.5).

Use a fixture that returns the assembled `Config` and the env dict, parametrised
by `(mutator, expected_error)` so the test body is written once (the
`@destiny-config` "fixture builds doubles, returns them; test lists the fixture"
pattern, `rental-manager/tests/conftest.py:240-266`).

## 7.5 Pure unit tests for the validator and the marker

`rsync.validate_server_command` (§3.7) and `encode_request`/`decode_request`
(§3.6) are pure and deserve table-driven unit tests with **no** fixtures or
doubles:

- the §3.5 matrix: for each `(action, direction)`, a correctly-shaped argv
  passes and the wrong `--sender` presence fails;
- a trailing path `!= remote_path` fails; a missing `.` fails;
- each rejected option class (`--rsync-path`, `--files-from`, `--log-file`,
  `--link-dest`, a non-numeric `--bwlimit=…`, an unknown `--foo`) fails;
- the allowlisted options and a representative build-dependent `-…e32.iLsfCIvu`
  short cluster pass;
- `decode_request(encode_request(name, action))` round-trips; a tampered marker
  (bad prefix, bad base64, wrong shape, unknown action) raises `ValueError`.

`auth_info.parse` gets a unit test that feeds a real ed25519 certificate's
`SSH_USER_AUTH` line (generate with `ssh-keygen -s`) and asserts both returned
fields equal the expected authorized-keys bodies (host key and CA key), plus a
non-ed25519 line raises `InvalidAuthInfo`.

## 7.6 NixOS test (`checks.rsync-dump-restore`)

The existing VM test (`flake-module.nix:45-391`) stands up an OpenBao node plus
two "site" nodes and runs real pull/push rsync backups. **Factor it out of
`flake-module.nix` into its own file** — the normative skeleton is
`skeleton/nixos-test.nix` — and have `flake-module.nix` import it:

```nix
checks.rsync-dump-restore = pkgs.testers.runNixOSTest (import ./nixos-test.nix {
  inherit self pkgs lib;
  backups = backups;   # the buildPythonApplication already in scope
});
```

The factored test covers the **entire §3.5 direction × action → sender matrix**
(all four cells: dump×{push,pull} and restore×{push,pull}) plus a negative case
proving `sshd-agent` rejects an out-of-bounds request. Because a matrix cell's
data only moves if `sshd-agent` accepted the correct `--sender` for that cell
(`validate_server_command`, §3.7), the per-cell data assertions *are* the matrix
assertions. The two sites are each simultaneously a client (for the job they own)
and a server (for the peer's job), so one shared `jobsByName` with a push job
owned by siteA and a pull job owned by siteB drives all four transfers. Updating
it to the new trust model:

1. Provision the CA the way `init-ca` does: mount `ssh-backups-ca`
   (`flake-module.nix:189-192` already does), import the generated CA
   (`:194-199`), and create the **`sshd-agent`** role with
   `default_critical_options.force-command =
   "/run/current-system/sw/bin/clan-destiny-backups sshd-agent"` and
   `allowed_critical_options = "none"` (replace the permissive role at
   `:201-218`, which currently sets `allowed_critical_options = "force-command"`).
   Name the role `sshd-agent` and the policy path `ssh-backups-ca/sign/sshd-agent`
   (`:227`).
2. On the site nodes set `services.openssh.settings.ExposeAuthInfo = true` and
   `TrustedUserCAKeys = <CA pub>` (the test already sets `TrustedUserCAKeys`,
   `:93`; add `ExposeAuthInfo`). Keep `PermitRootLogin = "yes"` (`:92`).
3. The site config JSON (`:283-307`, `:337-361`) gains `fqdn`,
   `ssh.knownHosts` (each site's host key body → the peer's node name/fqdn), and
   `ssh.ca.publicKeyPath`. The job `remoteHost`/`remotePath` stay; the client no
   longer needs `ssh-keyscan` to learn the peer command — but it still needs the
   peer host key in `~/.ssh/known_hosts` for ssh host verification (keep
   `:315-317`, `:371-374`).
4. Run `clan-destiny-backups -c <cfg> dump` (no `run` subcommand now, §4.1) and
   assert the data arrives (`:324-331`, `:381-388`) — proving the server-side
   `sshd-agent` authorised and `exec`'d rsync.

This test is the authoritative end-to-end proof that the role lockdown, the
request marker, the host-key identity mapping, and the argv validation all work
together. Add a negative VM assertion if practical: a client that tampers with
the marker's `job_name`, or asks for a `remotePath` outside the job, is rejected
with a `clan-destiny-backups: {"error":…}` line on rsync's stderr.

The NixOS test driver type-checks/lints the `testScript` with Astral `ty` +
`ruff` (not mypy/pyflakes — the manual is stale); keep the script clean under
those. Do not set `skipTypeCheck`/`skipLint`.

## 7.7 Test-tree hygiene

Remove the stale committed artifacts surfaced while scoping: the dead
`__pycache__` entries for `config_v2`/`config_v3`/`test_config_v2`/`test_config_v3`
(there are no such source files), and the WIP `breakpoint()` leftovers
(`sshd_agent/command.py` and `tests/test_sshd_agent.py`) are replaced by the real
implementations. The `.mypy_cache/3.12` tree is build detritus; ensure it is
git-ignored, not committed.
