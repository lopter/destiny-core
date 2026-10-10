<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §6 Toolbelt `backups` command and OpenBao provisioning

Baselines: `toolbelt/commands/vault.py`, `toolbelt/__init__.py`,
`toolbelt/commands/utils/clan.py` at destiny-core `63f414d`. All OpenBao
operations shell out to the `bao` CLI with `BAO_TOKEN`/`BAO_ADDR` and
`-format=json`, matching the existing `vault` command's style
(`vault.py:192-214,275-318,403-460`). OpenBao SSH-engine semantics are grounded
against openbao `988c88d7ef`.

## 6.1 New `backups` command group

Add a `backups` group to the `clan-destiny` toolbelt and register it in
`toolbelt/__init__.py` alongside the others (`__init__.py:45-50`,
`main.add_command(commands.backups)`), exported from `commands/__init__.py`. It
has one subcommand now: `init-ca` (§6.2). Like the `vault` subcommands that touch
clan vars, decorate command bodies that call `clan vars set` with
`@utils.clan.ensure_root_directory` (`clan.py:10-21`) so they only run from a
clan repo root.

## 6.2 `backups init-ca`

A one-off, operator-run command that provisions the SSH CA. Signature:

```
clan-destiny backups init-ca [--clan-vars-machine nsrv-sfo-ashpool]
                             [--pass-dir io/lightsd/pki/vault]
                             [--vault-root-token-pass-name io/lightsd/pki/vault/root_token]
```

`--clan-vars-machine` (default `nsrv-sfo-ashpool`) is the machine argument passed
to `clan vars set` for the **shared** generators (a shared var still requires a
machine argument on the CLI; §6.4). The OpenBao token comes from `pass` exactly
as `rotate-approle` does (`vault.py:366-369,403-404`):
`BAO_TOKEN = utils.pass_store.show(vault_root_token_pass_name)`.

**Pre-flight (bail if already provisioned).** List mounts and bail if
`ssh-backups-ca/` exists, so a re-run never clobbers a live CA:

```
mounts = json.loads(bao("secrets", "list", "-format=json"))
if "ssh-backups-ca/" in mounts: error+exit  # idempotency guard
```

If `init-ca` fails partway, it does **not** roll back; the operator cleans up
(documented in `--help`). Order the steps so the destructive/registering ones are
last.

**Steps:**

1. **Generate the CA keypair** in a `0700` RAII temp dir under `/run` using
   `ssh-keygen`:
   `ssh-keygen -t ed25519 -N "" -C "clan-destiny backups CA" -f /run/<tmp>/ssh-backups-ca`.
   Use `tempfile.mkdtemp(dir="/run")` + `os.chmod(0o700)` + a `try/finally`
   `shutil.rmtree` (the private key must never touch persistent storage).

2. **Escrow the private key in `pass`** at
   `io/lightsd/pki/vault/ssh-backups-ca/private-key`
   (`utils.pass_store.set(dest, priv_key_text)`). Rationale to record in the
   command's docstring: the vault **root token** is already escrowed in `pass`
   (`vault.py:303-310`), so storing the CA private key beside it does not lower
   the security bar — anyone who can read the root token can already mint any
   cert — and it makes CA recovery/rotation possible.

3. **Mount the SSH engine** at `ssh-backups-ca`:
   `bao secrets enable -path=ssh-backups-ca ssh`
   (API `POST /sys/mounts/ssh-backups-ca` `{"type":"ssh"}`; openbao
   `logical_system_paths.go:4381`, handler `logical_system.go:978`).

4. **Import the CA keypair as the default issuer**:
   `bao write ssh-backups-ca/config/ca private_key=@<priv> public_key=@<pub>`
   (path `config/ca`, `UpdateOperation`; openbao `path_config_ca.go:34,43`;
   import fields `private_key`/`public_key`/`generate_signing_key`/`key_type`,
   `fields.go:23-59` — we pass our own keys, so `generate_signing_key` is left at
   its default and the provided pair wins).

5. **Publish the CA public key** to clan vars:
   `clan vars set <machine> clan-destiny-backups-ca/ssh-public-key` (feeding the
   public key text on stdin, like `utils.clan.vars_set`, `clan.py:24-32`). This
   is the value the NixOS module deploys as `TrustedUserCAKeys` and
   `ssh.ca.publicKeyPath` (§5.4.2, §5.3).

6. **Create the `sshd-agent` role** — the heart of the lockdown
   (`bao write ssh-backups-ca/roles/sshd-agent - <<EOF … EOF`, JSON body):

   ```json
   {
     "key_type": "ca",
     "allow_user_certificates": true,
     "allow_user_key_ids": true,
     "default_user": "root",
     "allowed_users": "root",
     "ttl": "1h",
     "max_ttl": "24h",
     "default_critical_options": {
       "force-command": "/run/current-system/sw/bin/clan-destiny-backups sshd-agent"
     },
     "allowed_critical_options": "none",
     "default_extensions": {},
     "allowed_extensions": ""
   }
   ```

   Field grounding (openbao `path_roles.go`, `988c88d7ef`):
   `allow_user_certificates` (`:295-302`), `allow_user_key_ids` (`:327-338`),
   `default_user` (`:121-131`), `allowed_users` (`:185-200`), `ttl`/`max_ttl`
   (`:227-248`), `default_critical_options` (`:266-275`),
   `allowed_critical_options` (`:249-256`), `default_extensions` (`:276-285`),
   `allowed_extensions` (`:257-265`). Leave `allowed_extensions` unset/empty (do
   not send `"*"`). The exact semantics of `"none"` and the empty extensions list
   are §6.3 — read it, they are load-bearing and the naive reading is wrong.

7. **Write the signer policy** `ssh-backups-signer` from the relocated policy
   file (§6.5):
   `bao policy write ssh-backups-signer <ssh-backups-signer.hcl>`. Contents:
   ```hcl
   path "ssh-backups-ca/sign/sshd-agent" {
     capabilities = ["create", "update"]
   }
   ```
   (The sign endpoint is `sign/:role`, `UpdateOperation`; openbao
   `path_sign.go:15,24`. `create`+`update` cover it.)

`init-ca` does **not** create the AppRole; that is `rotate-approle` (§6.4).

## 6.3 Why `allowed_critical_options = "none"` (and `allowed_extensions = ""`)

This is the single most security-critical configuration value in the system, and
the obvious reading of it is wrong. Grounding: `calculateCriticalOptions`
(openbao `builtin/logical/ssh/path_issue_sign.go:297-321`) and
`calculateExtensions` (`:323-377`), `988c88d7ef`.

`calculateCriticalOptions` does, in effect:

```go
if len(requestCriticalOptions) == 0 {
    return role.DefaultCriticalOptions   // caller sent none -> role default applies
}
if role.AllowedCriticalOptions != "" {
    for opt := range requestCriticalOptions {
        if !slices.Contains(split(role.AllowedCriticalOptions, ","), opt) {
            return error("critical options not on allowed list")
        }
    }
}
return requestCriticalOptions            // caller's options REPLACE the default
```

Three facts follow:

1. The role's `default_critical_options` is applied **only when the caller sends
   no `critical_options`**. If the caller sends any, the default is discarded and
   the caller's map is used (after validation). So "default is unconditionally
   applied" is **false** — the correct statement is "default applies when, and
   only when, the caller supplies nothing, and a supplied option that survives
   validation replaces it wholesale."

2. `allowed_critical_options = ""` (empty, the field default) **skips validation
   entirely** — empty means *allow any caller-supplied critical option*, the
   opposite of "allow none". Setting it empty would let any AppRole holder mint a
   cert with their **own** `force-command` and run arbitrary commands as `root`.
   This is the current (pre-refactor) exposure.

3. `allowed_critical_options = "none"` makes the allowlist the single literal
   token `"none"` (there is no special-casing of the string `"none"`, and no
   `"*"` wildcard for critical options, unlike extensions). No real option is
   named `"none"`, so **any** caller-supplied `critical_options` fails validation
   and the sign request is rejected; a caller who supplies nothing falls through
   to the role default `force-command`. Net effect: the forced command cannot be
   overridden — exactly the property we need — achieved not by "default always
   wins" but by "default wins when nothing is supplied, and anything supplied is
   rejected."

The client honours this by **not sending `critical_options` at all** (§4.3); the
role default `force-command` is what ends up on every cert.

Extensions use the *inverse* convention. `calculateExtensions` validates
caller-supplied extensions against `allowed_extensions` unless it is `"*"`; an
empty `allowed_extensions` therefore makes the split list `[""]`, so any real
extension name is rejected — empty means *deny all caller extensions*. With
`default_extensions = {}` and `allowed_extensions` empty, the cert carries **no
extensions** (no `permit-pty`, no `permit-*-forwarding`) and the caller cannot
add any. Combined with the forced command, the SSH session can do nothing but run
`clan-destiny-backups sshd-agent`. (This asymmetry — empty critical-options =
allow-all, empty extensions = deny-all — is why the role uses the `"none"`
sentinel for the former and a plain empty value for the latter.)

## 6.4 The shared `backups` AppRole via `rotate-approle`

Create the AppRole with the **existing** `vault rotate-approle`
(`vault.py:347-462`), pointed at the relocated policy:

```
clan-destiny vault rotate-approle \
  --role backups \
  --vault-policy-path <importlib.resources path to ssh-backups-signer.hcl> \
  --vars-generator clan-destiny-backups-common \
  --machine nsrv-sfo-ashpool
```

This creates/rotates AppRole `backups` with `token_policies=ssh-backups-signer`,
reads its role-id/secret-id, and `clan vars set`s
`clan-destiny-backups-common/vaultRoleId` and `…/vaultSecretId`
(`vault.py:452-456`) — the §5.4.1 generator.

**Required change to `rotate-approle`:** today it derives the policy *name* from
the `--role` (`vault_policy_name = role`, `vault.py:412`) and `token_policies=`
that same name (`vault.py:432`). The backups AppRole is `backups` but its policy
is `ssh-backups-signer`. Decouple them: set
`vault_policy_name = vault_policy_path.stem` (the `.hcl` filename without
extension) and `token_policies={vault_policy_name}`. Then `--role backups` with
`ssh-backups-signer.hcl` yields AppRole `backups` carrying policy
`ssh-backups-signer`. This is a strict generalisation; existing callers whose
role name equals their policy filename are unaffected. (`init-ca` already wrote
the policy in §6.2 step 7; `rotate-approle` re-writing it from the same file is
idempotent — `vault.py:458-460`.)

**Why one shared AppRole is safe (the design's key claim).** The `backups`
AppRole's only capability is `create`/`update` on
`ssh-backups-ca/sign/sshd-agent` (§6.2 step 7). The `sshd-agent` role forces
`force-command = clan-destiny-backups sshd-agent` and rejects any caller-supplied
critical option (§6.3) and grants no extensions. Therefore the *only* thing the
AppRole can produce is a short-lived cert that, when used, runs
`clan-destiny-backups sshd-agent` as `root` on a CA-trusting host — and that
agent independently re-authorises every request by host-key identity, job
ownership, host role, mount state, and rsync-argv validation (§3). A stolen
AppRole on host X cannot run arbitrary commands, cannot read or write arbitrary
paths, and cannot impersonate another host (the agent checks the *presented host
key*, which the thief does not control beyond their own host). Sharing the
AppRole across all hosts therefore grants no host more than it already had, and
avoids per-host AppRole sprawl. Because clan shared vars are identical on every
machine, every machine ends up with the same `vaultRoleId`/`vaultSecretId` — by
design.

## 6.5 Relocating the OpenBao policy files into `@destiny-core`

Today `rotate-approle` reads policies from a sibling-checkout filesystem path
`../destiny-config/library/vault-policies/<ROLE>.hcl` (`vault.py:357-364,
395-401`). (Note: that directory exists in `@destiny-config` but is referenced by
*no* code — there is nothing else to migrate; the wiring is introduced here, not
relocated.) Move the policy `.hcl` files into the toolbelt Python package so they
travel with the code and `@destiny-core` need not reach into `@destiny-config`
(which it cannot depend on):

- Add a package-data directory, e.g.
  `toolbelt/toolbelt/vault_policies/*.hcl`, one policy per file for readability.
  Carry over the existing five (`buildbot-workers.hcl`, `certbot.hcl`,
  `nginx.hcl`, `starrs-gate.hcl`, `vault-snapshooter.hcl`) and add the new
  `ssh-backups-signer.hcl` (§6.2 step 7).
- Ship them as package data: `include_package_data=True` is already set
  (`toolbelt/setup.py`), add a `package_data`/`MANIFEST.in` entry for
  `vault_policies/*.hcl` (and the matching Nix `buildPythonApplication` will pick
  them up since the package is installed from source).
- Change `rotate-approle`'s default policy resolution from the
  `../destiny-config/...` filesystem path to `importlib.resources`:
  ```python
  from importlib import resources
  if vault_policy_path is None:
      ref = resources.files("toolbelt.vault_policies") / f"{role}.hcl"
      # materialise to a real path for `bao policy write`:
      with resources.as_file(ref) as p: vault_policy_path = p  # inside the call scope
  ```
  Because `bao policy write` needs a filesystem path, use
  `importlib.resources.as_file` (it yields a real path, extracting from a zip if
  needed) for the duration of the `bao` call. The explicit `--vault-policy-path`
  option still overrides (used by `init-ca`'s caller for `ssh-backups-signer`).

This makes all inline policies live in one repository with no cross-repo
indirection, each in its own readable `.hcl`, extracted at runtime via
`importlib.resources`.
