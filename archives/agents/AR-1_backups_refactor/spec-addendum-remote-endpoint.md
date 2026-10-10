<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# Spec addendum — `remote_endpoint` (decouple the SSH target from the identity)

A user-approved enhancement to the 2026-06-13 backups refactor, added while
wiring the first real rsync job (the etke-cc QEMU VM push, jellicent →
ashpool). It does not change the §0.2 trust model; it separates one conflated
concept. The authoritative v1 spec and `backups-refactor-vs-spec.md`
(alongside this file) are unchanged — this file records the delta.

## The problem

`remote_host` was doing two jobs at once:

1. **The SSH connection target.** `RsyncCommands` builds the rsync remote as
   `f"{remote_host}:{remote_path}"`, so `remote_host` is the name ssh dials.
2. **The authorization identity.** On the server, `sshd-agent` asserts
   `cfg.fqdn == job.remote_host`, and the client embeds the job in the request
   marker; the host-key → fqdn map (filtered to `.kalessin.fr`) resolves the
   caller to `job.local_host`. So `remote_host` is also the `.kalessin.fr`
   identity the whole authn/authz chain is pinned to.

For the etke-cc job these two must differ. The `.kalessin.fr` names route over
Tailscale, but this backup must run over a **direct public-IPv6** link
(`nsrv-sfo-ashpool.v6.clan-destiny.net`). If we changed `remote_host` to the v6
name to move the connection, the sshd-agent authz on ashpool would break
(`cfg.fqdn` is `nsrv-sfo-ashpool.kalessin.fr`, not the v6 name), and the
caller/job identity resolution (keyed to `.kalessin.fr`) would no longer match.

The first implementation worked around this with a **global ssh_config hack** on
jellicent: a system-wide `programs.ssh.extraConfig` block mapping
`Host nsrv-sfo-ashpool.kalessin.fr → HostName nsrv-sfo-ashpool.v6.clan-destiny.net`.
That kept the `.kalessin.fr` identity but rewrote the connection at the OpenSSH
layer. It was correct but blunt: it lived outside the backups config, affected
*every* ssh invocation to that host on jellicent (not just the backup), and
hid a per-job concern in a machine-global file.

## The solution

A new optional per-job field, `remote_endpoint` (JSON `remoteEndpoint`, Nix
`remoteEndpoint`), names the **SSH connection host** explicitly. The two roles
are now separate:

- `remote_endpoint` — where ssh actually connects. `RsyncCommands` dials
  `remote_endpoint or remote_host` as the host in the `host:remote_path`
  argument (`rsync.py` `_make_src_dst`). When `remote_endpoint` is `None`, this
  is byte-identical to the previous behaviour (it falls back to `remote_host`).
- `remote_host` — unchanged in meaning: the authenticated `.kalessin.fr`
  identity used by the request marker and the `sshd-agent` authz
  (`cfg.fqdn == job.remote_host`, caller host-key → `.kalessin.fr` fqdn). The
  identity is untouched; only the connection target moves.

For etke-cc: `remoteHost = "nsrv-sfo-ashpool.kalessin.fr"` (identity),
`remoteEndpoint = "nsrv-sfo-ashpool.v6.clan-destiny.net"` (connection). ssh
connects over IPv6 to the v6 name; ashpool's sshd-agent still authorizes the
`.kalessin.fr` identity exactly as before.

Validation is lenient: `remote_endpoint` carries no hard requirement and is
ignored for `restic-b2` jobs (which have no SSH transport).

## Why no `HostKeyAlias`

When ssh connects to `remote_endpoint`, it must verify that host's key. We do
**not** set `-o HostKeyAlias`. The v6 endpoint names
(`nsrv-{cdg-jellicent,sfo-ashpool}.v6.clan-destiny.net`) are added to the hosts'
existing `knownHosts` entries in destiny-config `library/nix/knownHosts.nix`
(same ed25519 key — same physical host), so they flow into the generated
`/etc/ssh/ssh_known_hosts` (`ssh.nix` maps `hostNames` → `publicKey`). ssh
therefore verifies the endpoint's host key **directly under the endpoint name**,
which is plain, correct host-key verification — no alias indirection needed.

(The earlier ssh_config hack relied on the same `man ssh_config` fact from the
opposite direction: with `HostName` set and no `HostKeyAlias`, OpenSSH keys the
host-key lookup under the `HostName`. `remote_endpoint` makes that implicit
rewrite explicit and scoped to the one job, so the reasoning collapses to "the
name we dial is the name whose key we trust".)

The v6 names are deliberately **not** `.kalessin.fr`, so the backups identity
map (which `sshd-agent` builds by filtering `typed-tags.knownHosts` to
`.kalessin.fr` and keying by ed25519 body) is unchanged: each host's key still
resolves to its `.kalessin.fr` fqdn, no v6 name leaks into an identity, and the
public-key-body uniqueness assertion still holds.

## What was removed

The global jellicent ssh_config override added in clan-destiny `1f59813`
(the `programs.ssh.extraConfig` `Host nsrv-sfo-ashpool.kalessin.fr → HostName …`
block in `machines/nsrv-cdg-jellicent/configuration.nix`) is deleted in
clan-destiny `1510234`. With `remote_endpoint` set, `RsyncCommands` dials the
v6 name directly, so the machine-global rewrite is obsolete. The v6 names stay
in destiny-config `knownHosts.nix` — they are how the v6 host key is trusted,
not part of the hack.

## Cross-repo touch points

| Repo | Commit | Change |
| --- | --- | --- |
| destiny-core | `95097e1` | `config.BackupJob.remote_endpoint`; `RsyncCommands` dials `remote_endpoint or remote_host`; `RsyncBackupJob` threads it (transfer + interactive renderer); tests (endpoint-None byte-identical, endpoint dialed when set, identity marker unaffected, `remoteEndpoint` JSON round-trip) |
| clan-destiny | `7cdb0c2` | `remoteEndpoint` job-submodule option (`nullOr str`, default `null`); emitted in `/etc/clan-destiny-backups.json` |
| destiny-config | `26a0633` | set `remoteEndpoint = "nsrv-sfo-ashpool.v6.clan-destiny.net"` on the `qemu_etke_cc` job (keep `remoteHost` = `.kalessin.fr`); v6 names already in `knownHosts.nix` |
| clan-destiny | `1510234` | remove the obsolete jellicent ssh_config `HostName` override (added in `1f59813`) |

## Behavioural compatibility

`remote_endpoint = None` (every other job) is byte-identical to the prior
behaviour: `RsyncCommands` falls back to `remote_host`, and the NixOS VM test
(which sets no endpoint) exercises all four §3.5 matrix cells and the
out-of-bounds rejection unchanged. The change is purely additive.
