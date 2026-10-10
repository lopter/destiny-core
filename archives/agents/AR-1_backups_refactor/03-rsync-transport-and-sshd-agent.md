<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §3 rsync transport and the `sshd-agent` protocol

This is the security core. Normative skeletons: `skeleton/rsync.py`,
`skeleton/sshd_agent.py`. Baselines: `dump/rsync.py`, `sshd_agent/command.py`,
`sshd_agent/auth_info.py` at destiny-core `63f414d`.

## 3.1 What changed conceptually

Before: the **client** chose the server-side command and embedded it in the
certificate's `force-command` critical option (`ssh_ca.py:66-70` sends
`critical_options={"force-command": shlex.join(command)}`; the test role
`allowed_critical_options = "force-command"` lets it, `tests/conftest.py:139`,
`flake-module.nix:212`). Anyone holding the AppRole could therefore mint a cert
that runs an arbitrary root command on any CA-trusting host.

After: the **role** fixes `force-command` to `clan-destiny-backups sshd-agent`
and forbids the caller from setting any critical option
(`allowed_critical_options = "none"`, §6.3). The client conveys the *real* rsync
server invocation out-of-band, as a base64 request marker in `--rsync-path`
(§3.6), which surfaces in `SSH_ORIGINAL_COMMAND`. `sshd-agent` authenticates the
caller, authorises the job, validates the rsync argv `rrsync`-style, and only
then `exec`s `rsync --server`.

## 3.2 `auth_info.parse` returns host key **and** signing CA

`sshd-agent` needs two fields out of the presented certificate: the embedded host
public key (to identify the caller) and the signature key (to pin the CA).
Extend `auth_info.parse` (`auth_info.py:11-58`) to return both.

`SSH_USER_AUTH` is the file named by the `--ssh-user-auth` option
(`command.py:18-23`); with `ExposeAuthInfo = yes` it contains **one line per
successful auth method**. Find the publickey-certificate line — it begins
`publickey ssh-ed25519-cert-v01@openssh.com `; iterate lines rather than
assuming a single line (the current `read_text().strip().split(" ")` at
`auth_info.py:16` assumes one line — fix that).

Parse the base64 certificate blob as SSH wire format (the existing `read_string`
helper, `auth_info.py:61-78`, is correct and reused). The ed25519 certificate
fields, in order (draft-miller-ssh-cert-06 §2; the leading key-type string is
field 1):

| # | Field | Used? |
| --- | --- | --- |
| 1 | key type string (`ssh-ed25519-cert-v01@openssh.com`) | gate: must be ed25519 |
| 2 | nonce | skip |
| 3 | **pk** (32-byte ed25519 host key) | → caller identity |
| 4 | serial | skip |
| 5 | type (user=1) | skip |
| 6 | key id | skip |
| 7 | valid principals | skip |
| 8 | valid after | skip |
| 9 | valid before | skip |
| 10 | critical options | skip |
| 11 | extensions | skip |
| 12 | reserved | skip |
| 13 | **signature key** (CA public key blob) | → CA pin |
| 14 | signature | skip |

`parse` returns a small result (a `NamedTuple`/dataclass) with two base64
strings, each the standard authorized-keys body of the respective key:

- `host_key`: `base64(string("ssh-ed25519") || string(pk))` — exactly today's
  return value (`auth_info.py:53-58`), and exactly the second token of an
  `ssh-ed25519 AAAA…` line. This is the key into `config.ssh.known_hosts` (§1.5).
- `ca_key`: `base64(field 13)`. Field 13 already **is** the wire blob
  `string("ssh-ed25519") || string(ca_pk)` for an ed25519 CA, so its base64 is
  the second token of the CA's `.pub` file — directly comparable to
  `config.ssh.ca.public_key_path` (§3.3).

Non-ed25519 certificate type (field 1 ≠ `ssh-ed25519-cert-v01@openssh.com`)
raises `InvalidAuthInfo`; `sshd-agent` maps that to the "only ed25519" error
(§3.3). Keep `read_string`'s bounds checks.

## 3.3 `sshd-agent` authentication and authorisation

`sshd-agent` is a normal `clan-destiny-backups` subcommand (§4.1) run by sshd as
the forced command. Its options (`command.py:15-24`) stay envvar-driven:
`--ssh-client` (`SSH_CLIENT`), `--ssh-connection` (`SSH_CONNECTION`),
`--ssh-user-auth` (`SSH_USER_AUTH`, an existing readable file),
`--ssh-original-command` (`SSH_ORIGINAL_COMMAND`). It reads its config from the
default `-c` path (`/etc/clan-destiny-backups.json`), so the forced command is
just `clan-destiny-backups sshd-agent` (no `-c` needed in production).

Perform these checks **in order**; on the first failure, emit the error and exit
non-zero (§3.7). The CA pin and host-key checks come before parsing the request
or touching the filesystem.

1. **Parse the certificate** (§3.2). `InvalidAuthInfo` due to a non-ed25519 type
   → error `"Authentication failed: only ed25519 host public key are supported"`.
2. **Pin the CA.** Read `config.ssh.ca.public_key_path`, take its second
   whitespace token, compare to the parsed `ca_key`. Mismatch → error
   `"Authentication failed: certificates can only be signed by the backups CA"`.
   (sshd already verified the signature cryptographically via
   `TrustedUserCAKeys`; this pins the *specific* CA so a cert from any other
   trusted CA cannot drive the agent.)
3. **Identify the caller.** `from_fqdn = config.ssh.known_hosts.get(host_key)`.
   `None` → error `"Authentication failed: not matching host for the presented
   public key"`.
4. **Decode the request** from `SSH_ORIGINAL_COMMAND` (§3.6). On any decode/shape
   failure → error `"Could not decode request from \`SSH_ORIGINAL_COMMAND\`"`.
   The decoded object is `{"job_name": str, "action": "dump"|"restore"}`; parse
   it with a `match` statement.
5. **Job ownership.** Look up `job = config.jobs_by_name[job_name]` (missing →
   error). Require `from_fqdn == job.local_host` (the caller must own the job) —
   else error. Require `config.fqdn == job.remote_host` (this host must be the
   job's remote) — else error. Require `job.type == BackupType.RSYNC` — else
   error.
6. **Endpoint health check.** `await utils.check_path_health(job.remote_path)`
   returns a `PathHealth`. The path must both exist and live on a mounted
   filesystem before a transfer is accepted into it (writing into a
   non-existent or unmounted mountpoint would land on the root filesystem).
   `PathHealth.MISSING` → error `"Authorization failed: remote_path does not
   exist"`. `PathHealth.NOT_MOUNTED` → error `"Authorization failed:
   remote_path is not mounted"`. Existence is checked *before* mountedness
   because `findmnt --target` exits non-zero for a non-existent path, which
   would otherwise collapse the two distinct operator-actionable failures
   into one opaque error.
7. **Validate the rsync argv** (§3.5) against the job and action. Failure →
   error.
8. **Exec.** Replace the process with the validated `rsync --server …` argv via
   `os.execvp("rsync", argv)` so rsync speaks its protocol directly on the SSH
   channel's stdin/stdout (§3.8).

## 3.4 Identity recap

- `from_fqdn` (caller) = fqdn that owns the host key embedded in the cert =
  `job.local_host`. The caller authenticates as **its own host key**; the cert
  merely makes sshd trust it and carries the forced command. (`SSH_CLIENT`/
  `SSH_CONNECTION` source IP is available but **not** used for authz — host-key
  identity is stronger and stable across NAT/Tailscale.)
- `config.fqdn` (this host, the server) = `job.remote_host`.

## 3.5 The direction × action → sender matrix (normative)

A job's `direction` is from `local_host`'s view. `local_host` is always the SSH
client; `remote_host` is always the server running `sshd-agent`. The rsync
**server** carries `--sender` iff the server is the data *sender*:

| action | direction | data flows | server is | server argv has `--sender`? | `--delete` reaches server? |
| --- | --- | --- | --- | --- | --- |
| dump | push | local → remote | receiver | no | yes (server receives) |
| dump | pull | remote → local | sender | **yes** | no |
| restore | push | remote → local | sender | **yes** | no |
| restore | pull | local → remote | receiver | no | yes (server receives) |

So: `server_has_sender = (action, direction) in {(dump, pull), (restore, push)}`.

Grounding: rsync emits `--sender` exactly when the client is the receiver
(`options.c:2598-2599`, `!am_sender`, rsync `3305a7a0`), and emits the delete
family only on the sending client (`options.c:2807-2831`), so the server sees
`--delete` only when it is the receiver. The client's own `mirror_copy` (§3.6)
chooses src/dst to realise the data-flow column; rsync then generates the
server argv with the correct `--sender`/`--delete`.

## 3.6 `RsyncCommands` changes

Delete the dead/non-mirror builders: `copy` (`rsync.py:79-87`),
`_make_server_src_dst` (`rsync.py:90-95`), and `server_mirror_copy`
(`rsync.py:97-121`). The server argv is no longer constructed on the client (the
old `server_mirror_copy` fed the now-removed client-chosen `force-command`);
rsync itself generates it on the wire, and `sshd-agent` validates it.

Keep and extend the client builder:

- `mirror_copy(action, direction, identity_file, certificate_file, *, job_name)`
  returns the client rsync argv. It selects src/dst per §3.5 (`_make_src_dst`
  generalised to take `(action, direction)`), keeps the `--rsh=ssh -i key -i
  cert …` plumbing (`rsync.py:23-43`), the mirror options
  (`--hard-links --acls --xattrs --sparse --numeric-ids` and `--delete` only on
  the directions where the client is the receiver), and **adds**
  `--rsync-path=<marker>` where:

  ```
  marker = "clan-destiny-backups-request:" + base64url(compact_json({"jobName": job_name, "action": action.value}))
  ```

  Use URL-safe base64 (`base64.urlsafe_b64encode`) so the marker carries no
  shell metacharacters and survives `shlex.split` on the server as a single
  token. The JSON is compact (`separators=(",", ":")`). Because the marker is
  what rsync uses as the remote command name, `SSH_ORIGINAL_COMMAND` on the
  server becomes exactly `clan-destiny-backups-request:<b64> --server [--sender]
  -<flags>e<blob> . <remote_path>`.

- Add a static/standalone **validator** (used by `sshd-agent`, §3.7), kept in
  `rsync.py` so the client and server rules live together:

  ```python
  def validate_server_command(argv, *, action, direction, remote_path) -> list[str]
  ```

  It raises `RsyncValidationError(msg)` on rejection, else returns the argv to
  exec (with `argv[0]` already replaced by `"rsync"`).

## 3.7 `validate_server_command` (rrsync-style, default-deny)

Input `argv` is `SSH_ORIGINAL_COMMAND` `shlex.split` with the marker token
already popped. Prior art is `support/rrsync` (rsync `3305a7a0`): it requires
`command[0] == "rsync"`/`command[1] == "--server"` (`rrsync:164-167`), detects
direction via a leading `"--sender "` (`rrsync:171`), and validates options
against allow/deny tables (`rrsync:27-129`) and paths against the restricted dir
(`rrsync:295-339`). We are stricter because **we generated the command** and know
its exact shape. Rules:

1. `argv[0]` must be `"--server"`. (After popping the marker, the first real
   token is `--server`; rsync always writes it first, `options.c:2596`.)
2. `--sender` may appear at most once and **only** immediately after `--server`;
   its presence must equal `server_has_sender(action, direction)` (§3.5).
3. Exactly one short-option cluster token: a single token matching
   `^-[A-Za-z]*(e[0-9]*\.?[A-Za-z]*)?$` (rrsync tolerates the same `-e` blob,
   `rrsync:197`). The trailing `e<blob>` is **build- and negotiation-dependent**
   (`options.c:3003-3047`, compile-time `CAN_SET_SYMLINK_TIMES`/`ICONV_OPTION`,
   negotiated protocol) — never string-equality it. Short options here carry no
   path and cannot change rsync's mode, so accept the cluster as-is.
4. Long options: **default-deny allowlist.** Accept only:
   - no-arg behaviour flags: `--numeric-ids`, `--new-compress`, `--sparse`,
     `--one-file-system`, and the delete family
     (`--delete`, `--delete-before`, `--delete-during`, `--delete-delay`,
     `--delete-after`, `--delete-excluded`, `--force`);
   - `--<name>=<value>` tuning whose value is purely numeric:
     `--compress-level`, `--bwlimit`, `--block-size`, `--max-delete`,
     `--timeout`, `--contimeout` (validate the value with `str.isdigit`).

   Reject **everything else**, explicitly including any option that takes or
   embeds a path or changes mode: `--rsync-path`, `--server` (duplicate),
   `--daemon`, `--config`, `--rsh`/`-e` as a separate token, `--files-from`,
   `--*-from`, `--log-file`, `--out-format`, `--compare-dest`, `--copy-dest`,
   `--link-dest`, `--temp-dir`, `--partial-dir`, `--remote-option`/`-M`,
   `--protect-args`/`--secluded-args`. Default-deny means new dangerous options
   in future rsync versions are rejected until explicitly allowed.
5. Trailing positional arguments: exactly `.` then one path token. The path token
   must equal `remote_path` (the job's, from config). Reject any other or
   additional positional. (rsync sends `. <path>`, `main.c:604-615`.)

On any rule failure raise `RsyncValidationError`. On success return
`["rsync", *argv]`.

Note `--delete*` is allowlisted regardless of direction (it is harmless on a
sender and the client is the only producer of these tokens); the real boundaries
are rules 2 (data-flow direction) and 5 (path pinning), which a compromised
client cannot bypass to read or write outside `remote_path` or to flip a
backup-receive into a data-exfil send.

## 3.8 Exec, not subprocess

`sshd-agent` must `os.execvp("rsync", validated_argv)` (replace the process) so
rsync's protocol speaks directly over the inherited stdin/stdout (the SSH
channel). Do not `subprocess.run` it. The backups package already propagates
`rsync` (`flake-module.nix:31-36`), and the systemd/sshd PATH includes
`/run/current-system/sw/bin`, so `execvp` resolves it.

## 3.9 Error reporting

All protocol JSON is compact, single-line. Errors are written to **stderr**,
each prefixed `clan-destiny-backups: ` followed by the compact error object, e.g.

```
clan-destiny-backups: {"error":"Authentication failed: not matching host for the presented public key"}
```

then exit `1`. The success path emits no JSON — rsync takes over stdio. The
initiating `clan-destiny-backups dump`/`restore` on the client side sees rsync
fail and can scrape the prefixed line from rsync's stderr. The exact error
strings are normative (they are listed verbatim in §3.3 and §3.6); keep them
byte-for-byte so the client can match them.
