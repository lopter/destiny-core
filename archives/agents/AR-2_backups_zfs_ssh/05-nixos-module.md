<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §5 NixOS module — `clan-destiny//library/nix/nixosModules/backups.nix`

Baseline: `backups.nix` at clan-destiny `2e3981d`. Companion value-setter:
`@destiny-config//library/nix/nixosModules/backups.nix` (`d218f0a`). The module
already implements the full `AR-1§5` SSH-CA wiring; the ZFS delta is small because
ZFS reuses that wiring intact.

## 5.1 Overview of changes

1. `jobsByName.<n>.type` accepts `"zfs"` (§5.2).
2. `localPath`/`remotePath` may be ZFS dataset names, so their option types must
   admit a non-path string (§5.2).
3. Add `jobsByName.<n>.zfsRawSend` (`bool`, default `false`) and
   `jobsByName.<n>.zfsRetention` (the GFS policy submodule, §4.3.1) (§5.2).
4. The "participates in SSH transport" and "is a backup server" predicates count
   `zfs` jobs, so the existing `ssh` block, the CA-trust settings, and the shared
   generators cover ZFS hosts (§5.3).
5. The backups package gains a `useZfs ? true` argument (via `callPackage`) that
   puts the `zfs` CLI on its PATH; the module gains a `package` option defaulting
   to a host-appropriate variant, so the agent's `os.execvp("zfs", …)` resolves on
   ZFS hosts while hosts without ZFS (IoT/aarch64, darwin) get a buildable,
   `zfs`-free package (§5.4).
6. Retention is the GFS `zfsRetention` policy (§4.3.1); it is in-band (driven by
   the dump), so the module wires **no extra systemd timer** for it. The module
   does add an explicit `TimeoutStartSec` to the oneshot service and `KillMode`
   so a hung run cannot silently disable backups (§5.4).
7. Emit an eval-time **warning** for any `zfs` job with `direction = "pull"`:
   restore-pull is unsupported (§5.2).
8. Add a **global** (non-per-job) option `clan-destiny.backups.zfs.syncSnapPrefix`
   (default `"clan-destiny-backups:"`) — the sync-snapshot prefix (§2.2, §4.6),
   rendered into the JSON as `zfs.syncSnapPrefix`:
   ```nix
   options.clan-destiny.backups.zfs.syncSnapPrefix = mkOption {
     description = ''
       Prefix of the tool's own ZFS sync snapshots (fleet-wide). Scopes which
       snapshots retention may prune and what the client creates (§2.7, §2.2).
     '';
     type = str;          # the Python validator (§4.6) is the source of truth for the charset
     default = "clan-destiny-backups:";
   };
   ```
   It is global because it is the tool's fleet-wide identity (§4.6); render it as a
   top-level `zfs` object in `clan-destiny-backups.json` alongside `jobsByName`.

No change to the certificate, the generators' contents, `TrustedUserCAKeys`,
`ExposeAuthInfo`, `knownHosts`, the uniqueness assertion, or the
`PermitRootLogin` assertion (`backups.nix:222-231,357-396`): the ZFS agent
presents and is validated by the identical machinery as rsync.

## 5.2 Job submodule: `zfs` type, dataset paths, `zfsRawSend`

In the `jobsByName` submodule (`backups.nix:31-149`):

- Add `"zfs"` to the `type` enum (`backups.nix:35-38`):
  ```nix
  type = mkOption {
    description = "The backup method used by this job.";
    type = enum [ "restic-b2" "rsync" "zfs" ];
  };
  ```
- `localPath` is currently `type = path` (`backups.nix:54-61`). A ZFS dataset
  (`stash/volumes/foo`) is not a Nix `path` (no leading `/`, and `path` would try
  to coerce it to a store path). Change it to `type = either path str` (**not**
  bare `str`): the existing B2/rsync jobs set `localPath` from upstream options
  (e.g. `config.clan-destiny.certbot-vault.configDir`) that may be `types.path`
  *path literals*, which bare `types.str` would reject — `either path str` accepts
  both a path literal and a dataset string with no coercion surprise. Extend the
  description to say it is an absolute filesystem path for `rsync`/`restic-b2` jobs
  and a **dataset name** for `zfs` jobs. `remotePath` is already
  `nullOr nonEmptyStr` (`backups.nix:79-87`) and needs only a description update.
  The Python validator (§4.4) enforces the path-vs-dataset rule per type at
  build time via the `checkPhase` (`backups.nix:276-281`), so the Nix side does
  not need to discriminate — keep the option types permissive and let
  `validate-config` be the single source of truth (the same division of labour
  `AR-1§5.2` established for the hooks rule).
- Add `zfsRawSend`:
  ```nix
  zfsRawSend = mkOption {
    description = ''
      Use a raw `zfs send -w` for this job, so the backup target stores
      encrypted blocks and never needs the dataset key. Only valid for `zfs`
      jobs. Raw incrementals must chain from a raw source.
    '';
    type = bool;
    default = false;
  };
  ```

- Add `zfsRetention` — the GFS policy submodule (§4.3.1). The restic `retention`
  duration string is left untouched (it stays a B2 concept); `zfs` jobs express
  retention as counts:
  ```nix
  zfsRetention = mkOption {
    description = ''
      Grandfather-Father-Son retention for this `zfs` job: how many recent,
      daily, weekly, monthly, and yearly sync snapshots to keep on the backup
      dataset after a successful dump (§2.7). Count-based, so it needs no clock.
      Omit (null) to keep every snapshot. Only valid for `zfs` jobs.
    '';
    type = nullOr (submodule {
      options = {
        keepLast    = mkOption { type = int; default = 0; };
        keepDaily   = mkOption { type = int; default = 0; };
        keepWeekly  = mkOption { type = int; default = 0; };
        keepMonthly = mkOption { type = int; default = 0; };
        keepYearly  = mkOption { type = int; default = 0; };
      };
    });
    default = null;
  };
  ```

`oneFileSystem`'s description (`backups.nix:88-95`) already notes it is "not
honored" for some job types; extend it to mention `zfs` jobs ignore it too.

**Warn on zfs pull jobs.** Emit an eval-time warning for any job with
`type == "zfs" && direction == "pull"` (restore-pull is unsupported, §2.5.3),
mirroring the Python validator's warning (§4.4). It is a warning, not an assertion
(dump-pull is valid). `lib.warnIf`/`lib.warn` print only when the wrapped value is
**forced**, so fold the warnings into the value that is *guaranteed* to be forced —
the `jobsByName` attrset consumed by `builtins.toJSON` at `backups.nix:275` — not
an unused let-binding:
```nix
warnZfsPull = jobs:
  let bad = lib.filterAttrs (_: d: d.type == "zfs" && d.direction == "pull") jobs;
  in lib.foldl'
       (acc: n: lib.warn
         # parens are load-bearing: function application binds tighter than `+`,
         # so an unparenthesized `lib.warn "a" + "b" acc` mis-parses.
         ("clan-destiny.backups: zfs pull job '${n}': restore is unsupported "
          + "(restore-pull); back up only")
         acc)
       jobs (lib.attrNames bad);
# … then render `builtins.toJSON (warnZfsPull jobsByName)`.
```

The generated JSON (`backups.nix:233-282`) needs no structural change: the
job submodule attrs (including `zfsRawSend` and `zfsRetention`) are emitted as-is
into `jobsByName` (`backups.nix:243-244`), and `zfs` jobs need no per-job secret
hydration (no `passwordPath` — that is B2-only, `backups.nix:240-242`).

## 5.3 Broaden the rsync predicates to "SSH transport"

The module gates the `ssh` block, the shared generators, and the server-trust
settings on rsync participation (`backups.nix:181-188`). ZFS uses the same
transport, so these predicates must include `zfs`:

```nix
isSshTransportJob = details: details.type == "rsync" || details.type == "zfs";
# This host drives the job (SSH client).
isSshClient = details: isSshTransportJob details && details.localHost == fqdn;
# This host serves the job (runs sshd-agent).
isBackupServer = lib.any
  (details: isSshTransportJob details && details.remoteHost == fqdn)
  (builtins.attrValues cfg.jobsByName);
participatesInSshTransport =
  lib.any isSshClient (builtins.attrValues cfg.jobsByName) || isBackupServer;
```

Rename the existing `isRsyncJob`/`isRsyncClient`/`participatesInRsync`
(`backups.nix:181-188`) to the `*SshTransport*`/`*SshClient*` forms above, or
keep the names and broaden the bodies — either way every current use site
(`participatesInRsync` at `backups.nix:251,357`; `isBackupServer` at
`backups.nix:384`) now also fires for zfs jobs. Because the predicates feed the
`ssh` block emission (`backups.nix:251-267`), the shared generators
(`backups.nix:357-380`), and the `TrustedUserCAKeys`/`ExposeAuthInfo` server
settings (`backups.nix:384-396`), a host with a zfs job automatically gets the
same CA trust and credentials as an rsync host. No other change is needed for the
security wiring — the cert, the role, and the agent are identical (§6).

`config.OpenBao`'s `FilePath` fields stay satisfiable everywhere the config loads
because the generators deploy on every participating host, exactly as `AR-1§5.5`
arranged.

## 5.4 The `zfs` CLI on PATH — a `useZfs` build flag, not an unconditional dep

The agent does `os.execvp("zfs", …)` (§3.8) and the client pipeline runs
`zfs send`/`receive`/`list`/`snapshot` (§2), so `zfs` must be on the PATH of the
`clan-destiny-backups` process on hosts that run zfs jobs. But the package is
deployed to **every** host (`environment.systemPackages = [ cfg.package ]`,
`backups.nix:283`), including hosts with no ZFS at all — and the nixpkgs `zfs`
userspace package is **Linux-only** (`meta.platforms` is gated through `// isLinux`
for every entry, `pkgs/os-specific/linux/zfs/generic.nix`). An unconditional
`zfs` dependency therefore makes the package **fail to evaluate** on darwin (the
fleet builds `packages.aarch64-darwin.backups`, and `genie` is a darwin host) and
needlessly bloats the closure on small aarch64 IoT hosts. So `zfs` must be
**conditional**.

**The package takes `useZfs ? true` via `callPackage`.** Extract the backups
package into a `callPackage`-able function (`library/python/backups/package.nix`)
so `useZfs` is a real overridable formal — the current inline closure cannot be
`.override`-d for a free variable. Add `zfs` to the **runtime-tools list that
feeds the wrapper's `--prefix PATH`**, not to a (non-existent) `propagatedBuildInputs`
— the merged package puts `gzip openssh restic rsync util-linux` on PATH via
`makeWrapperArgs --prefix PATH` + lists them in `nativeCheckInputs`
(`backups/flake-module.nix`), and that is the correct lever for `os.execvp`
resolution:

```nix
# library/python/backups/package.nix
{ lib, python3Packages, makeWrapper
, gzip, openssh, restic, rsync, util-linux, zfs
, useZfs ? true }:
let runtimeTools = [ gzip openssh restic rsync util-linux ]
      ++ lib.optionals useZfs [ zfs ];
in python3Packages.buildPythonApplication {
  pname = "backups"; /* … */
  nativeBuildInputs = [ makeWrapper ];
  nativeCheckInputs = runtimeTools ++ [ /* openbao dobles pytest … */ ];
  makeWrapperArgs = [ "--prefix" "PATH" ":" (lib.makeBinPath runtimeTools) ];
}
# flake-module.nix — the BARE package output must be buildable on darwin, where
# `zfs` does not exist. The package function defaults `useZfs ? true`, but the
# flake instantiation passes a platform-aware default so the aarch64-darwin output
# evaluates; the module (below) refines it per-host on Linux:
#   backups = pkgs.callPackage ./package.nix {
#     useZfs = pkgs.stdenv.hostPlatform.isLinux;   # bare darwin output -> false
#   };
#   packages.backups = backups;
# `backups.override { useZfs = … }` works because callPackage wraps the function in
# makeOverridable; `.override` survives the flake perSystem wiring.
```

The platform-aware **flake** default is load-bearing and distinct from the module
default below: `genie` (darwin) never imports the module, so only the flake
instantiation's `useZfs = stdenv.hostPlatform.isLinux` keeps
`destiny-core.packages.aarch64-darwin.backups` (and thus `nix flake check`/`show`)
evaluating. The module default refines it further per Linux host.

**The module gains a `package` option with a host-appropriate default.** Rather
than make each host remember to `.override { useZfs = false; }` (a foot-gun — a
forgotten override is a broken darwin build or a bloated IoT closure), derive the
default from the host's own ZFS posture so a new non-ZFS host is correct by
omission:

```nix
options.clan-destiny.backups.package = lib.mkOption {
  type = lib.types.package;
  default =
    # `boot.supportedFilesystems` reads back as an attrset of bools (the listOf-str
    # form is coerced away on read, nixos `tasks/filesystems.nix`), so test the
    # attribute — do NOT `lib.elem "zfs"` it (that throws on the `{ }`/non-zfs hosts
    # this default is meant to handle).
    let hostHasZfs = config.boot.supportedFilesystems.zfs or false;
    in destiny-core'.backups.override { useZfs = hostHasZfs; };
  defaultText = lib.literalMD "the backups package, `zfs` on PATH iff the host has ZFS";
  description = "The clan-destiny-backups package (override to toggle ZFS support).";
};
```

Route the module's package references (`environment.systemPackages`, the systemd
`ExecStart`, the `checkPhase`) through `cfg.package`. A ZFS host
(`boot.supportedFilesystems.zfs = true`) auto-gets `useZfs = true`; Btrfs/ext4 hosts
and the rpi auto-get `false`; darwin (`genie`) never imports this module, but its
flake *package output* is now buildable because the default elsewhere is `useZfs =
false` for non-Linux. A host that must deviate sets
`clan-destiny.backups.package = destiny-core'.backups.override { useZfs = false; }`
explicitly. (`validate-config` in the `checkPhase` is pure Python/pydantic and runs
`no` `zfs`, so `useZfs = false` does not break the build-time check — important, it
must run on the rpi build too. Keep the new `keepWithin`-free GFS validators pure,
i.e. no `zfs` subprocess at import, §4.4.)

**Hosts without ZFS support** (must resolve to `useZfs = false`; all do so
automatically under the `supportedFilesystems` default):

| Host | Arch | ZFS | Note |
| --- | --- | --- | --- |
| `nsrv-sfo-ashpool`, `nsrv-cdg-jellicent`, `nsrv-cfr-scylla`, `nsrv-cfr2-mulogo`, `wks-sfo-wintermute` | x86_64-linux | yes | `useZfs = true` |
| `rpi-cdg-hass` | aarch64-linux | no (ext4 SD) | `useZfs = false` (closure bloat) |
| `lady-3jane`, `nsrv-sfo-jaguar`, `trifle-nebula` | x86_64-linux | no (Btrfs+LUKS) | `useZfs = false` |
| `genie` | aarch64-darwin | impossible | module not imported; the darwin **package output** needs `useZfs = false` to evaluate |

**systemd hardening of the dump service** (`backups.nix:323-339`). A `Type=oneshot`
service defaults to `TimeoutStartSec=infinity`, so a hung run (a stalled transfer
the SSH `ServerAlive*` guards somehow outlive, a wedged `zfs`) would never be killed
and would silently block the daily schedule. Set an explicit `TimeoutStartSec=`
(sized to the longest expected transfer + margin) so a hung run fails and the
existing `onFailure` notify-fail email fires, and keep `KillMode=control-group` (the
default) so the backgrounded ControlMaster `ssh` is reaped with the unit (§1.4.2).
Consider `OnCalendar=` for the timer rather than `OnUnitActiveSec`, whose semantics
are fragile for a oneshot that never enters the "active" state.

## 5.5 destiny-config companion module

`@destiny-config//library/nix/nixosModules/backups.nix` (`d218f0a`) sets the
concrete jobs. The first real `zfs` job is added there, not in the library
module: set `type = "zfs"`, `direction`, `localHost`, `localPath` (a dataset),
`remoteHost`, `remotePath` (a dataset), optional `remoteEndpoint`, optional
`zfsRawSend`, optional `zfsRetention` (the GFS policy), and any push-only hooks.
The clan-destiny module (§5.2–§5.4) does
the rest. As with `AR-1§5.8`, document in that module that hooks are push-only and
that zfs `localPath`/`remotePath` are dataset names. No change is required to
*ship* this refactor with zero zfs jobs configured — the schema and agent simply
go unused until the first zfs job appears, exactly as the rsync path waited for
its first job (`AR-1§5.8`; the etke-cc rsync job, destiny-config `d218f0a`, is the
first rsync job and stays rsync because its source volume is btrfs, not ZFS).
