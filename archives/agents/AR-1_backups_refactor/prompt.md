<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# `clan-destiny-backups` refactor

## Context & references (first prompt)

Ask Opus 4.8 on low reasoning to explore the following repositories:

- click: `~/src/python/click`
- openbao: `~/src/golang/openbao` with a deeper look at:
  - the SSH secrets engine
  - the `bao` CLI
- dobles: `~/src/python/dobles`
- pytest: `~/src/python/pytest` with a deeper look at:
  - how fixtures work
- clan-core: `~/src/nix/clan-core` with a deeper look at:
  - the concept of clan vars using sops-nix.
- `~/projs/clan-destiny/wip` (`@clan-destiny`) with a deeper look at:
   - `library/nix/nixosModules/backups.nix`
     - and its sibling module in `~/projs/destiny-config` (`@destiny-config`)
- `~/projs/destiny-core/wip` (`@destiny-core`) with a deeper look at:
   - `library/python/backups`
   - `library/python/toolbelt` and its vault subcommand
- nixpkgs: `~/src/nix/nixpkgs/nixos-unstable` with a deeper look at:
  - the nixos test driver

Ask Opus 4.8 on low reasoning to read the following:

- `man sshd_config`
- `https://www.ietf.org/archive/id/draft-miller-ssh-cert-06.txt` §2.1.4

Spawn one agent per item.

My next prompt will be a design document for a Python 3.14 project across all those items.

~~- cpython: `~/src/python/cpython`~~
~~- restic: `~/src/golang/restic`~~
~~- rsync: `~/src/c/rsync`~~

---

Here is a new version of the design document, can you review it again? Let me know what I missed.

---

This line has been edited: read it from `~/archives/claude/clan-destiny/archives/2026-06-10_backups_refactor_v2.md`.

Regarding Python 3.14 let's use it if it brings any improvement to the codebase (e.g. `eager_task` on `asyncio.TaskGroup.create_task` was very useful in a previous project). 3.13 is still the default in Nixpkgs an simpler in that way, I'm pretty sure we can make `dobles` work on 3.14 if need be (and does not already). I don't think we need to explore it but we have cpython at `~/src/python/cpython` if we need to check something in the standard library.

Some text below has been ~~removed out~~ and kept as ~~striked context~~ so we don't loop back on previous ideas.

## Introduction

`@destiny-core//library/python/backups` implements the command `clan-destiny-backups` which does backups orchestration: it uses backup tools (currently `restic` or `rsync`) and calls them with arguments based on a global configuration file of *backup jobs*. `clan-destiny-backups` itself is called on daily basis through a systemd timer.

`@clan-destiny//library/nix/nixosModules/backups.nix` is the NixOS module for `clan-destiny-backups`. The module's configuration is defined in `@destiny-config//library/nix/nixosModules/backups.nix`.

This document describes extensive modifications to `clan-destiny-backups` and its NixOS module.

`@destiny-core//library/python/toolbelt` implements the command runner `clan-destiny` to help `@clan-destiny//` operations.

This document describes a new `backups` sub-command to the `clan-destiny` toolbelt.

## `@destiny-core//library/python/backups`

The new set of commands for the `clan-destiny-backups` CLI is:

- `dump [--job name]`: get all backup jobs from the config for the local host and executes them all sequentially or only the ones specified via the `--job` option which can be specified multiple times;
- `restore [--job name]`: same as the dump command except the action is `restore` instead of `dump` and different hooks get executed around the restore command;
- `interactive job_name`: setup a temporary directory with scripts to either restore (to a given location) or dump the backup. The scripts do not assume that particular programs are on `PATH` (they can use `nix-shell`). The scripts are able to issue just in time secrets (e.g. SSH certificates) using proper RAII under `/run` (a tmpfs). The scripts should have options to override the pre/post dump or restore hooks. This command allows the `root` user to manually play with a particular backup job and help with the development of `clan-destiny-backups`;
- `interactive-issue-cert job_name`: hidden command called by the shell scripts written by the `interactive` command;
- `validate-config`: no changes;
- `sshd-agent`: as described below;

The `dump` and `restore` commands have hooks to execute commands on `local_host` when direction is push~~, `remote_host` when direction is pull~~.

Both the `{dump,restore}` commands and the dump/restore scripts from the `interactive` command continue to send emails using `BackupResult`. 

The `is-mounted` command is removed but its implementation remains used on both the remote and local sides for each backup job.

*In the future, I would like to write those actions somewhere, e.g. in a database, we could write a simple rust service that e.g: writes to a sqlite database, expose an endpoint we could scrape with VictoriaMetrics, as well as a simple dashboard to see the status of each jobs and trigger restore operations, while we would have grafana dashboard, I was describing a standalone interface implemented using leptos.*

### Package / class layout

We can keep the existing `clan_destiny` namespace package, with a `backups` package under it. Then under the `backups` package I believe we can unify the `dump` and `restore` packages and completely share the code between them. That code can live directly under the `backups` package.

### Configuration schema changes

`config.BackupJob` needs new `AbsolutePath` attributes for `{pre,post}_{dump,restore}_command` hooks. They will hold a path to a nix derivation output for a program to execute before or after the dump or restore process.

Those hooks are important: e.g. you don't backup or restore a Postgres database directly: you use `pg_{dump,restore}` instead. Hooks can only be supported on push jobs config validation needs to catch that and we need to make a note of it in the nix option description.

`config.OpenBao` needs a new `public_key_path` `AbsolutePath` field to hold the path set for the `ssh-public-key` var in the `clan-destiny-backups-ca` clan vars generator.

`config.SSH` needs a new `known_hosts: dict[str, str]` to hold an index of SSH host public key → fqdn.

`config.Config` needs a new `fqdn: str` field so that we don't call `socket.getfqdn()` and get something unexpected. Since the value of this field is host-dependent we can remove the `--fqdn` option of the `validate-config` command as well as `config.ValidationContext`.

### Hooks support in `BackupResult`

The `BackupResult` class tracks stdout & stderr for subprocesses executed during a backup job, along a simple events log. We need to extract its stdout/stderr/return_code logic in a `ProcessResult` class such that we can have `BackupResult.{pre,post}_hook` and `BackupResult.run` `ProcessResult` attributes.

### `BackupJob` changes

The `BackupJob` abstract class becomes the spine of the program.

`BackupJob` gains a `_result: BackupResult | None` attribute and instead of receiving `tmp_dir` as an argument `BackupJob` should instead implement `__{enter,exit}__` for proper RAII on `_tmp_dir` (the attribute becomes "private"). `__exit__` ~~should reset the `result` and `tmp_dir` attributes (so that we don't try to access a deleted `_tmp_dir`) or~~ marks `BackupJob` as invalidated (so that the `BackupJob` instance cannot be reused).

`BackupJob.run` is replaced:

```python
class BackupJob:

    def _dump(self, local_path: Path) -> None:
        raise NotImplementedError

    def _restore(self, local_path: Path) -> None:
        raise NotImplementedError

    def _log_failure(self, msg: str) -> BackupResult:
        assert self._result is not None
        self._result.log.append(msg)
        logger.error(f"{self.name}: {msg}")
        return self._result

    def dump(self) -> BackupResult:
        assert self._tmp_dir is not None
        # Convenience so that the caller doesn't
        # have to deal with optional types:
        assert self._result is not None
        result: BackupResult = self._result

        local_path: Path
        if not self._pre_dump_command:
            local_path = self.local_path
        else:
            new_path = self._pre_dump()
            status = result.pre_hook.returncode
            if status:
                msg = f"`pre_dump_command` failed and returned {status}"
                return self._log_failure(msg)
            if new_path is None:
                msg = "`pre_dump_command` did not print the new path to dump"
                return self._log_failure(msg)
            else:
                try:
                    new_path = new_path.resolve(strict=True)
                except OSError as ex:
                    return self._log_failure(
                        f"Couldn't resolve the path returned by "
                        f"`pre_dump_command`: {ex}"
                    )
                try:
                    local_path = self.local_path.resolve(strict=True)
                except OSError as ex:
                    msg = f"Couldn't resolve `local_path`: {ex}"
                    return self._log_failure(msg)
                if (
                    not new_path.is_relative_to(local_path)
                    and (
                        not new_path.is_relative_to(self._tmp_dir)  # self._tmp_dir has been resolved in __enter__
                        or new_path == self._tmp_dir
                    )
                ):
                    return self._log_failure(
                        f"The path returned by `_pre_dump_command` must be "
                        f"rooted under `local_path` or `tmp_dir`, got: {new_path}"
                    )
            local_path = new_path

        self._dump(local_path)
        if self._post_dump_command:
            self._post_dump(local_path)

        return result

    def restore(self) -> BackupResult:
        # Same pattern as dump method, maybe dump and restore could call a
        # generic method parametrized on a BackupAction enum rather than
        # duplicating a non-trivial implementation. The generic method will
        # need to branch on the BackupAction enum to account for the
        # restore/dump × direction matrix.

    def _pre_dump(self) -> Path | None:
        # Calls the configured command, reads the new path to dump from its
        # stdout, strips whitespace around it and returns it. Returns None if
        # the hook failed to execute or we couldn't read the path. Properly
        # translates exceptions from subprocess to returncode 127 (not found)
        # or 126 (not executable).
        #
        # Hooks are called with the environment variables
        # `CLAN_DESTINY_BACKUPS_{JOB,ACTION,LOCAL_PATH,TMP_DIR}`
        # set. CLAN_DESTINY_BACKUPS_RUN_STATUS=ok|failed is set for _post_dump

    …
```

### `sshd_agent` command changes

The `sshd_agent` function (`click` command) implements an API for the client whom initiated an SSH connection during its backups job. The SSH connection is authenticated with a certificate issued just in time with the critical option `force-command` set to `/run/current-system/sw/bin/clan-destiny-backups sshd-agent`.

`sshd_agent` finds the certificate in `SSH_USER_AUTH` and its `ssh_user_path` argument (which contains one line per successful method) to extract the following fields:

- the public key (3rd field) is looked up in `config.ssh.known_hosts` the variable `from_fqdn` is set with the result of the lookup or `None`;
- the signature key (13th field) to make sure the certificate was signed by the `ssh-backups-ca`.

If the certificate wasn't signed by `ssh-backups-ca` then the following error is returned:

```json
{
    "error": "Authentication failed: certificates can only be signed by the backups CA"
}
```

If the public key look up failed because the presented public key wasn't ed25519 then the following error is returned:

```json
{
    "error": "Authentication failed: only ed25519 host public key are supported"
}
```

If `from_fqdn` is `None` then the following error is returned:

```json
{
    "error": "Authentication failed: not matching host for the presented public key"
}
```


From `sshd_agent` reads a JSON object like from `SSH_ORIGINAL_COMMAND` used to populate the `ssh_original_command` argument:

```json
{
  "job_name": "string",
  "action": "dump or restore"
}
```

`ssh_original_command` is formatted as such: `clan-destiny-backups-request:<base64 encoded JSON> <rsync flags and arguments...>` it is split with `shlex.split` and the first element is popped and must match `clan-destiny-backups-request:<base64 encoded JSON>`, otherwise the following error is returned:

```json
{
    "error": "Could not decode request from `SSH_ORIGINAL_COMMAND`"
}
```

The object received from `json.load` could be parsed using the `match` statement.

Then `sshd_agent` exits with another error if `from_fqdn != job.local_host` is not responsible for `job_name` according to the config. Likewise `sshd_agent` compares `config.fqdn` with `remote_host` for the job config and exits with an error if they don't match. We also need to make sure `job.type == BackupType.RSYNC` or return an error.

Then `sshd_agent` uses `utils.is_mounted` to make sure that the backup's `remote_path` is mounted and if it isn't then `sshd_agent` exits with another error.

Then `sshd_agent` validates the other elements returned by `shlex.split` using `rrsync`-style validation:

- the trailing path must equal the job's `remotePath`;
- the direction (`--sender` present or not) must match the `action` × `job.direction`;
- reject any option that carries its own path or changes rsync's mode;
- transfer-tuning flags are allowed to vary.

The validation could be implemented in `RsyncCommands`. If the validation fails then `sshd_agent` exits with an error.

Otherwise `sshd_agent` starts rsync for the backup job identified by `job_name` using the validated rsync arguments.

All JSON is exchanged in a compact single-line format, JSON errors are returned on stderr prefixed with `clan-destiny-backups: ` for easy parsing.

### `RsyncCommands`

We need to use `--rsync-path` to set `clan-destiny-backups-request:<base64 encoded JSON>` with the backup request.

We can delete the non-mirror version of the command builders methods.

### Tests

You have two test suites to start / work with:

- a pytest test suite under the tests directory
- an rsync dump restore NixOS test
  - we can add more NixOS test if extending the existing suite is not practical

I prefer integration tests over unit tests. We can use `dobles` and its `expect` function to find balance between integration and unit tests. `dobles` could be useful to test the error handling in `sshd_agent` and use carefully crafted pytest fixtures in order to avoid repeating test function bodies.

## `@clan-destiny//library/nix/nixosModules/backups.nix`

The backups nixos module needs several changes:

- add a new `clan-destiny-backups-common` shared clan vars generator with the following shared vars:
  - the `vaultRoleId` & `vaultSecretId` shared secret vars along the `ssh-ca-public-key` value in the `clan-destiny-backups-common` vars generator.
    - I believe it's not necessary for `vaultRoleId` & `vaultSecretId` (i.e. the `backups` approle) to be host specific given that it can only be used to obtain an ssh certificate that allows the remote execution of `clan-destiny-backups sshd-agent` & that the `sshd_agent` command does the authz described previously.
    - IIUC shared clan vars generators need to be identical across all machines, I understand this means all machines will have `vault{Secret,Role}Id`.
    - Use `persist = true`;
- add a new `clan-destiny-backups-ca` shared clan vars generator with the following shared var:
  - `ssh-public-key` public value (`secret = false`);
  - we need a second generator because the set of machines that need the CA can be different from the set of machines that 
- when the host is the `remoteHost` for an rsync backup job:
  - We need to update `services.openssh.settings` with `ExposeAuthInfo = true` and `TrustedUserCAKeys`.
  - We need to assert that `services.openssh.settings.PermitRootLogin` is not set to `no`.
- to support the previously described config schema with:
  - `preDumpCommand`, `postDumpCommand`, `preRestoreCommand` and `postRestoreCommand` options of type `path` in the job submodule;
  - the new `ssh` and `openBao` config modules.
    - set `ca.publicKeyPath` to the same value as `TrustedUserCAKeys`.
    - set `ssh.{public,private}KeyPath` to the path for the entry in `config.services.openssh.hostKeys` of type `ed25519`.
    - to build the `ssh.knownHosts` index we can use same logic as in the `ssh.nix` module except we build a map that goes from public key to fqdn. Here is an ugly nix expression that does that, `nlib` in the expressions corresponds to nixpkgs' lib, while `lib` corresponds to `lib` attribute on the `destiny-config` flake: `nlib.mapAttrs' (h: details: nlib.nameValuePair (builtins.elemAt (builtins.split " " details.sshPubKey) 2) "${h}.kalessin.fr") (nlib.filterAttrs (_: details: ((details.sshPubKey or null) != null && (builtins.length (builtins.filter (h: nlib.hasSuffix ".kalessin.fr" h) details.hostNames)) > 0)) lib.knownHosts)`.
      - Please make that expression more readable break it into different functions and maybe the pipe Nixpkgs library function could be used.
      - `kalessin.fr` is hardcoded in the expression and we need to capture it in the first let statement in the module or in a new nix option.
      - Also we need to assert that two hosts don't share the same public key (e.g. from a copy paste error).

Pay respect to the case convention difference between Python and Nix (which `config.BaseModel` deals with).

## `@destiny-core//library/python/toolbelt`

We will add a new `backups` command to the `clan-destiny` toolbelt with the following sub-commands to help configure our OpenBao instance:

- `init-ca [--clan-vars-machine=nsrv-sfo-ashpool]`: One-off command to do the following items. The `--clan-vars-machine` option is here to provide a (default) machine to use to generate shared clan vars:
  - create an ed25519 key pair in a 0700 RAII tempdir in `/run` using `ssh-keygen`;
    - escrow the private key under `io/lightsd/pki/vault/ssh-backups-ca/private-key`;
      - we already have the vault root token in pass so this isn't worsening security;
  - mount the ssh secrets engine at `ssh-backups-ca`;
  - create the default issuer `POST /ssh-backups-ca/config/ca` using the key pair we just created;
  - clan vars set `clan-destiny-backups-ca/ssh-public-key`;
  - create the role `sshd-agent` with:
    - `default_critical_options = {"force-command": "/run/current-system/sw/bin/clan-destiny-backups sshd-agent"}`;
    - `allowed_critical_options = "none"`;
      - This ensures our `default_critical_options` is unconditionally used (see `builtin/logical/ssh/path_issue_sign.go` in the openbao sources)
    - `default_extensions = {}`;
      - restrict TCP/agent/X11 forwarding or PTY allocation;
    - `allowed_extensions` stays unset;
    - `default_user = "root"`;
    - `allowed_users = "root"`;
    - `ttl = "1h"`;
    - `max_ttl = "24h"`;
    - `allow_user_certificates = true`;
    - `allow_user_key_ids = true`;
    - set the policy `ssh-backups-signer`: `path "ssh-backups-ca/sign/sshd-agent" { capabilities = [ "create", "update" ] }`;

The `init-ca` command should first check if `ssh-backups-ca` exists and bail it it does. If `init-ca` fails mid way the operator will be left with the clean-up.

We can use the existent `vault rotate-approle` command to:

- create the approle `backups` with the `ssh-backups-signer` policy;
- clan vars set `clan-destiny-backups-common/vault{Role,Secret}Id`.

The vault policies files in `@destiny-config` used by the toolbelt are moved to `@destiny-core`, IIUC there is nothing private about them, it would make things a lot simpler since `@destiny-core` cannot depend on `@destiny-config`, all inline policies can be in a single repository (no indirections), and each policy within its own hcl file for best readability. The policies files are shipped as package data in the python package defined in `setup.py` we can extract them with `importlib.resources`.

---

Please write a specification `~/archives/claude/clan-destiny/archives/2026-06-10_backups_refactor_specification_v1/**.{py,md}` to serve as an implementation plan for a new agent. The specification should read as an authoritative document with no open questions, no changelog, those belong in our conversation, and numbered sections for easy referencing. The specification adds explanations for load-bearing choices (e.g. using `allowed_critical_options = "none"`, why we can share the vault approle credentials among hosts…) that may not be properly documented below. The specification is grounded in source code (file + line + revision/commit for file or repo).

Next let's discuss ambiguities or holes in the design, any correctness (security) issue around my usage of the SSH CA, and changes to the tests.

---

We need to add more context: please ask Opus subagents to:

- explore rsync at `~/src/c/rsync`;
- This line has been edited: read it from `~/archives/claude/clan-destiny/archives/2026-06-10_backups_refactor_v2.md`.

---

The conversation was rolled back, and the new prompt is about implementing the spec at `…`.

↑ sinon en fait peut-être que tu peux avoir plusieurs agents pour les différentes parties de la spec (au moin nix vs python) et ainsi limiter le contexte. Il faudra bien expliquer ça et voir aussi la feature de team d'agents dans claude code.

---

Round 1 (fable 5 high):

Follow-up 1:

- 1.5:
  - With an index built from this attrset:
    ```
    {
      "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTY…" = "host-a";
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5…" = "host-b";
    }
    ```
    The keys have two parts: the type of the ssh host key and the value of the ssh host key, do we need to compare those values separately in the `sshd_agent` command?
~~- 1.7:~~
  ~~- Good call, I am adding the check against `job.remote_host`;~~
- 3.7:
  - Do other commands in the toolbelt inlines vault policies, or do they use the policies written in `@destiny-config`? Maybe we should actually move them into `@destiny-core` there is nothing private about them. This way they are still "inline" but it's proper hcl files at least.
- 2: So the trick is to use `SSH_ORIGINAL_COMMAND` to pass the argument instead of stdin? We can do that because the field is simply unused and ignored by `sshd` is that right?

Follow-up 2:

Do you see any reason to keep the non-mirror versions of the command builders methods in `RsyncCommands`?

Round 2:

…

Ok, I think there is valid cases where the pre_dump hook would return local_path instead of subdirectory of it. I also think that _pre_dump should be side-effect free rather than let _post_dump deal with an unclean _pre_dump failure. I now have:

…

Regarding 1.2 pull vs push is about networking flexibility.

Regarding 2.3 isn't the `--fqdn` option for `ValidationContext` to be able to check a config from a different PoV (host) than the current one? (build host vs target host).
