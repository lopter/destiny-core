<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §5 NixOS module — `clan-destiny//library/nix/nixosModules/backups.nix`

Baseline: `backups.nix` at clan-destiny `05d3f72`. Companion value-setter:
`@destiny-config//library/nix/nixosModules/backups.nix` (`08aca12`). Cross-repo
references (clan-core vars, ssh.nix, typed-tags, vault.nix) are cited inline and
collected in §8.

## 5.1 Overview of changes

1. Two new **shared** clan vars generators: `clan-destiny-backups-common` (the
   `backups` AppRole creds) and `clan-destiny-backups-ca` (the CA public key)
   (§5.4). The existing per-machine `clan-destiny-backups` generator (B2
   secrets) is unchanged.
2. New job submodule options `preDumpCommand`, `postDumpCommand`,
   `preRestoreCommand`, `postRestoreCommand` (`path`), push-only (§5.2).
3. The generated `clan-destiny-backups.json` gains `fqdn`, a full `ssh` block
   (with `ca`/OpenBao, host keypair paths, and `knownHosts`), and the per-job
   hook paths (§5.3). The `checkPhase` drops `--fqdn`.
4. On hosts that are an rsync `remoteHost`, set `services.openssh.settings`
   `ExposeAuthInfo = true` and `TrustedUserCAKeys`, and assert `PermitRootLogin
   != "no"` (§5.7).
5. A `knownHosts` → `{ publicKeyBody = fqdn; }` map built from
   `config.clan-destiny.typed-tags.knownHosts`, with a uniqueness assertion
   (§5.6).

The module signature stays `{ self, config, lib, pkgs, ... }`. Add a `let`
binding `sshDomain = "kalessin.fr";` (§5.6 explains; promote to an option only if
a second domain ever appears — not now).

## 5.2 Job hook options

In the `jobsByName` submodule (`backups.nix:24-92`), add four options of type
`nullOr path`, default `null`:

```nix
preDumpCommand = mkOption {
  description = ''
    Absolute path to a program run on `localHost` before a dump, after the
    backup path is confirmed present and its filesystem mounted. Its stdout, if
    non-empty, replaces
    the path that gets dumped (it must resolve under `localPath` or the job's
    temporary directory). Hooks are ONLY honored on push jobs.
  '';
  type = nullOr path;
  default = null;
};
# postDumpCommand, preRestoreCommand, postRestoreCommand: same shape, adjust the
# description (post hooks additionally receive CLAN_DESTINY_BACKUPS_RUN_STATUS).
```

Add a module assertion (mirroring the Python rule, §1.3) so a misconfiguration
fails at build, not at runtime:

```nix
config.assertions = [
  {
    assertion = lib.all
      (job: job.direction == "push" || (job.preDumpCommand == null
        && job.postDumpCommand == null && job.preRestoreCommand == null
        && job.postRestoreCommand == null))
      (builtins.attrValues cfg.jobsByName);
    message = "clan-destiny.backups: hooks are only supported on push jobs.";
  }
  # plus the public-key uniqueness assertion (§5.6) and PermitRootLogin (§5.7).
];
```

## 5.3 Generated `clan-destiny-backups.json`

Extend the `writeTextFile` text (`backups.nix:122-140`). It must always include
`fqdn`; include `restic` when there are local B2 jobs (as today); include `ssh`
when this host participates in any rsync job as client or server (§1.6). Shape:

```
{
  "fqdn": "<hostName>.<domain>",
  "jobsByName": { "<name>": { …existing…, "preDumpCommand": …, … }, … },
  "restic": { … },                      # only if local B2 jobs
  "ssh": {                              # only if this host is an rsync client or server
    "publicKeyPath":  "<ed25519 host key>.pub",
    "privateKeyPath": "<ed25519 host key>",
    "knownHosts": { "<pubkey body>": "<fqdn>", … },
    "ca": {
      "addr": "https://<vaultFqdn>:<vault port>",
      "roleIdPath":   "<common.files.vaultRoleId.path>",
      "secretIdPath": "<common.files.vaultSecretId.path>",
      "authApprolePath": "approle",
      "tlsCaCert": "<clan-destiny-vault-common tlsCaCert path>",
      "enginePath": "ssh-backups-ca",
      "signerRole": "sshd-agent",
      "publicKeyPath": "<backups-ca ssh-public-key path>"
    }
  }
}
```

Sourcing each value (all are Nix store paths or strings available in module
scope):

- `fqdn` = `"${config.networking.hostName}.${config.networking.domain}"`
  (the `backups.nix:114` value, now also written into the JSON).
- ed25519 host key: pick the `ed25519` entry of
  `config.services.openssh.hostKeys` and use its `path` (private) and `path +
  ".pub"` (public):
  ```nix
  ed25519HostKey = lib.findFirst (k: k.type == "ed25519")
    (throw "clan-destiny.backups: no ed25519 host key configured")
    config.services.openssh.hostKeys;
  ```
- `ca.addr` / `ca.tlsCaCert` reuse the existing vault wiring: the vault fqdn is
  `self.inputs.destiny-config.lib.vault.fqdn` (see `vault.nix:11`), the port is
  `config.lib.clan-destiny.ports.vault` (see `vault.nix:9,68`), and the CA cert
  is the existing `clan-destiny-vault-common` generator's
  `files.tlsCaCert.path` (`vault.nix:171-179`). `tlsServerName` may be omitted
  (the Python model derives it from `addr`, `config.py:64-75`).
- `ca.roleIdPath`/`secretIdPath` = `commonVars.files.{vaultRoleId,vaultSecretId}.path`
  where `commonVars = config.clan.core.vars.generators.clan-destiny-backups-common`
  (§5.4).
- `ca.publicKeyPath` = `caVars.files."ssh-public-key".path` where
  `caVars = config.clan.core.vars.generators.clan-destiny-backups-ca` (§5.4) — the
  **same** path used for `TrustedUserCAKeys` (§5.7).
- `knownHosts` = §5.6.

`checkPhase` (`backups.nix:141-147`): drop the `--fqdn …` line; keep
`--ignore-missing-paths`. The `AbsolutePath` fields (hook paths, `ca.publicKeyPath`)
never trip path validation; the `FilePath` fields (host keys, role/secret id,
tlsCaCert) are filtered by `--ignore-missing-paths` at build time as today.

## 5.4 New shared generators

Mirror the house pattern for externally-set AppRole creds (`nginx.nix:53-66`,
`vault.nix:92-106`) and the shared public value (`vault.nix:171-179`,
`clan-destiny-vault-common`). Per clan-core (`8d5cb86a1`): a `prompts.<n>` with
`persist = true` materialises a `files.<n>` (default `secret = true`,
`0400 root root`) — see `generic-generator.nix:47,237-251,363` and the file
submodule `owner`/`group`/`mode`/`secret` at `generic-generator.nix:149-173` and
`settings-opts.nix:35-91`; `share = true` makes the value generated once and
reused across machines (`generic-generator.nix:314-317`); `files.<n>.path`
yields the deployed runtime path (`settings-opts.nix:50-72`).

### 5.4.1 `clan-destiny-backups-common` (AppRole creds, shared)

```nix
clan.core.vars.generators.clan-destiny-backups-common = {
  share = true;
  prompts.vaultRoleId = {
    persist = true;
    type = "hidden";
    description = "The OpenBao Role ID for the shared `backups` AppRole.";
  };
  prompts.vaultSecretId = {
    persist = true;
    type = "hidden";
    description = "The OpenBao Secret ID for the shared `backups` AppRole.";
  };
};
```

Owned `root:root 0400` by default — correct, because `clan-destiny-backups`
runs as `root` (`backups.nix:189-198`). The toolbelt populates these via
`clan vars set` (§6.4). The values are shared across the fleet on purpose
(§6.4 explains why this is safe).

### 5.4.2 `clan-destiny-backups-ca` (CA public key, shared, public)

```nix
clan.core.vars.generators.clan-destiny-backups-ca = {
  share = true;
  files."ssh-public-key".secret = false;   # public; stored in-repo, deployed plaintext
  prompts."ssh-public-key" = {
    persist = true;
    type = "multiline";
    description = "The backups SSH CA public key (TrustedUserCAKeys).";
  };
};
```

`init-ca` sets this via `clan vars set … clan-destiny-backups-ca/ssh-public-key`
(§6.2). It is `secret = false` so `files."ssh-public-key".path` resolves to an
in-repo store path readable at runtime (`settings-opts.nix:50-72`).

### 5.4.3 Why two generators

A host's roles differ: a backup **server** (rsync `remoteHost`) needs only the CA
public key (`TrustedUserCAKeys` + the `sshd-agent` CA pin); a backup **client**
(rsync `localHost`, or any restic host that signs) needs the AppRole creds.
Keeping the CA public key in its own generator lets the deploy set for the CA
differ from the deploy set for the AppRole. In practice (§5.5) both are deployed
to every participating host for schema uniformity, but the split keeps that a
policy choice rather than a structural constraint.

## 5.5 Deploy sets

Activate the generators on every host where the backups module participates in
rsync (client or server). Concretely, gate the new generators and the `ssh`
block on:

```nix
participatesInRsync =
  (lib.any (j: j.type == "rsync" && j.localHost == fqdn) (builtins.attrValues cfg.jobsByName))
  || (lib.any (j: j.type == "rsync" && j.remoteHost == fqdn) (builtins.attrValues cfg.jobsByName));
```

When `participatesInRsync`, declare both generators (so `roleIdPath` etc. always
resolve) and emit the `ssh` block. Deploying the AppRole creds to a pure server
is acceptable: the creds can only obtain a `sshd-agent`-locked cert (§6.4), so
they grant a pure server no new power. This keeps `config.OpenBao`'s `FilePath`
fields (`config.py:53-54`) satisfiable everywhere the config is loaded (§1.6).

## 5.6 `knownHosts` → public-key-body → fqdn map

Build the inverse of the SSH known-hosts map: key = the base64 body of a host's
`sshPubKey`, value = its fqdn. Source it from
`config.clan-destiny.typed-tags.knownHosts` (the option `ssh.nix:29` already
consumes, `typed-tags.nix:6-58`), matching the design's intent to "use the same
logic as `ssh.nix`". The design's one-line expression is rewritten readably with
`lib.pipe` and helper bindings; `kalessin.fr` is captured as `sshDomain`:

```nix
backupsKnownHosts =
  let
    hasKalessinFqdn = _host: details:
      details.sshPubKey != null
      && lib.any (lib.hasSuffix ".${sshDomain}") details.hostNames;
    # "ssh-ed25519 AAAA... comment" -> "AAAA..." (the wire-format body)
    keyBody = details: lib.elemAt (lib.splitString " " details.sshPubKey) 1;
    toEntry = host: details: lib.nameValuePair (keyBody details) "${host}.${sshDomain}";
  in
  lib.pipe config.clan-destiny.typed-tags.knownHosts [
    (lib.filterAttrs hasKalessinFqdn)
    (lib.mapAttrs' toEntry)
  ];
```

This matches the Python lookup key (§1.5, §3.2): both are the second token of an
`ssh-ed25519 <body>` line. `lib.splitString " "` + index `1` is the readable
equivalent of the design's `builtins.split " "` + index `2` (`builtins.split`
interleaves empty capture-group lists, so it needs index 2; `lib.splitString`
does not).

**Uniqueness assertion** — two hosts sharing a public key (e.g. a copy-paste
error) would silently collapse map entries and let one host impersonate another.
Assert the bodies are distinct before they collapse:

```nix
{
  assertion =
    let bodies = map keyBody (lib.filter (d: d.sshPubKey != null)
                  (builtins.attrValues config.clan-destiny.typed-tags.knownHosts));
    in lib.length bodies == lib.length (lib.unique bodies);
  message = "clan-destiny.backups: two knownHosts share the same SSH public key.";
}
```

(Use the pre-filter form so the count compares like with like; `keyBody` over the
filtered set.)

## 5.7 Server-side openssh settings

When this host is an rsync `remoteHost` for some job
(`isBackupServer = lib.any (j: j.type == "rsync" && j.remoteHost == fqdn)
(builtins.attrValues cfg.jobsByName)`), add under `lib.mkIf isBackupServer`:

```nix
services.openssh.settings.ExposeAuthInfo = true;
services.openssh.settings.TrustedUserCAKeys = caVars.files."ssh-public-key".path;
```

`ExposeAuthInfo` makes sshd write the per-connection auth methods (including the
presented certificate) to the `SSH_USER_AUTH` file that `sshd-agent` reads
(`man sshd_config`; the test already relies on it, `sshd_config.in:7`).
`TrustedUserCAKeys` tells sshd to accept certs signed by the backups CA
(`man sshd_config`: a cert with a principals list signed by a listed CA may
authenticate for the named principals). The cert's `valid_principals` is `root`
and there is no `AuthorizedPrincipalsFile`, so sshd requires the target username
(`root`) to appear in the cert — it does (§6.2).

The forced command is carried by the **certificate** (`force-command` critical
option), not by an sshd `ForceCommand`/`Match` block, so no `Match` block is
needed. sshd still applies `PermitRootLogin`; assert it is not disabled:

```nix
{
  assertion = config.services.openssh.settings.PermitRootLogin or "yes" != "no";
  message = ''
    clan-destiny.backups: this host is an rsync remoteHost; sshd must allow
    certificate root logins (PermitRootLogin must not be "no").
  '';
}
```

The fleet default is already `PermitRootLogin = "yes"` (`ssh.nix:37`); `"yes"`
and `"prohibit-password"` both work (cert/pubkey root auth is permitted). The
assertion only forbids `"no"`. Do not weaken `ssh.nix`'s global setting; this
module only asserts and, on servers, sets `ExposeAuthInfo`/`TrustedUserCAKeys`.

The backups package is already in `environment.systemPackages`
(`backups.nix:149`), so `/run/current-system/sw/bin/clan-destiny-backups` — the
role's forced command target (§6.2) — exists on servers.

## 5.8 destiny-config companion module

`@destiny-config//library/nix/nixosModules/backups.nix` currently sets only B2
jobs (`08aca12`, all on `nsrv-sfo-ashpool.kalessin.fr`). No change is required to
ship this refactor (there are no rsync jobs yet). When the first rsync job is
added there, it sets `type = "rsync"`, `direction`, `localHost`, `localPath`,
`remoteHost`, `remotePath`, and any push-only hook paths; the clan-destiny module
(this section) does the rest. Document in that module that hooks are push-only.
