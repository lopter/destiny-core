<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# `fsflip` service

A small Go service to declaratively manage (CRUD) ZFS **filesystem datasets** as
part of adopting ZFS in `@clan-destiny`. It creates datasets at activation time
during `nixos-rebuild switch`, reconciles their properties on a timer, and
deletes them on a delay from a periodic reaper.

`fsflip` = `fstab` → "fs table" → "fs flip".

## Scope

- `fsflip` manages **filesystem datasets** (`zfs create`, disko's `zfs_fs`):
  mountable POSIX filesystems. ZFS **volumes** (zvols, `zfs create -V`) — raw
  block devices with no mountpoint — are **out of scope**, alongside pools and
  key material.
- `fsflip` never creates or destroys ZFS **pools** (disko owns those) and never
  manages encrypted-key material (datasets inherit
  `encryption`/`keyformat`/`keylocation` from the pool root).
- A dataset is mounted by **exactly one owner**:
  - **fsflip** — a native `mountpoint` property + `canmount=on`, mounted by
    `fsflip` when it creates the dataset and by the upstream `zfs-mount.service`
    at boot; or
  - **NixOS `fileSystems`** — `mountpoint=legacy`, mounted by the generated
    `.mount` unit.

  A dataset must never be claimed by both (double-mount). This is asserted from
  Nix (see [NixOS integration](#nixos-integration-fsflipnix)).

**Owner-selection rule.** Native ZFS mounts have no `.mount` unit, so a consumer
cannot express a hard `RequiresMountsFor=` dependency on them — only ordering
(see [Consumer ordering](#consumer-ordering)). If a service needs a hard "this
path is mounted or I fail" dependency, keep that dataset in `fileSystems`
(`mountpoint=legacy`) instead. Use fsflip native-mount for datasets where boot
ordering is sufficient and the value is **runtime CRUD on an already-installed
machine** (disko is install-time only; `fileSystems` cannot create a dataset).

## Packages and commands — `@destiny-core//library/go/fsflip`

A Go module whose production code depends only on the standard library
(`testify` is a test-only dependency), shipping two binaries.

### `fsflip`

Reconciles the live system against the config. Flags:

- `--config` — path to the JSON config (below). Default
  `/etc/clan-destiny-fsflip.json`.
- `--dry-run` — boolean, **default `true`**. When true, `fsflip` prints the
  actions it would take and changes nothing. Callers that intend to mutate must
  pass `--dry-run=false`.
- `--allow-destroy` — boolean, **default `false`**. Enables the deletion
  lifecycle (wind-down + destroy). Set **only** on the reaper timer's
  `ExecStart`, so destruction happens only on timer ticks. Additionally ignored
  whenever `NIXOS_ACTION` is set, so an activation run can never destroy even if
  the flag were passed by mistake.

`fsflip` then needs no per-caller mode flag; it reads two environment signals at
startup:

- `NIXOS_ACTION` — set and exported by `switch-to-configuration` for the callers
  that run an activation script. Only three values ever reach `fsflip`:
  `switch`, `test`, `dry-activate`. `boot` and `check` exit before the
  activation script runs (`main.rs:1831` returns for `Check`; `main.rs:1851`
  `exit(0)`s for `Boot`, both after bootloader install but before spawning the
  activate script), so they are never observed; real boot leaves it unset.
  `fsflip` only special-cases `dry-activate` (force dry-run); any other value (or
  unset, when not early boot) means "apply per flags".
- **early boot** (pools not yet imported). The activation script runs at boot in
  *both* initrd modes — it *is* `prepare-root` (`top-level.nix` copies
  `bootStage2` to `prepare-root`) — but the environment differs:
  - **bash initrd** (`boot.initrd.systemd.enable = false`): stage-2 runs the
    activation script *before* `exec systemd`, so systemd is not up and
    `/run/systemd/system` is absent.
  - **systemd initrd** (`boot.initrd.systemd.enable = true`): activation runs
    from `initrd-nixos-activation.service`, chrooted into `/sysroot` *before*
    switch-root, with `IN_NIXOS_SYSTEMD_STAGE1=true` exported. Here `/run` is
    bind-mounted from the initrd, so `/run/systemd/system` may already exist —
    the env var, not the path, is the reliable signal.

  So `fsflip` treats it as early boot when **`IN_NIXOS_SYSTEMD_STAGE1=true` OR
  `/run/systemd/system` is absent** (both stdlib-only). The bootloader
  (`systemd-boot` vs GRUB) is irrelevant: it only selects the EFI boot manager,
  not stage-1 or activation timing.

| Caller | `NIXOS_ACTION` | early boot? | flags on `ExecStart` | Behavior |
| --- | --- | --- | --- | --- |
| real boot (either initrd) | unset | yes | `--dry-run=false` | **defer** (exit 0) |
| `nixos-rebuild switch`/`test` | `switch`/`test` | no | `--dry-run=false` | **apply**: create + mount + update; no destroy |
| `nixos-rebuild dry-activate` | `dry-activate` | no | `--dry-run=false` | **preview** (`--dry-run` forced) |
| `clan-destiny-fsflip.service` (boot) | unset | no | `--dry-run=false` | **apply**: create + mount + update; no destroy |
| `clan-destiny-fsflip-reap.service` (timer) | unset | no | `--dry-run=false --allow-destroy` | **apply + destroy** |
| human (default) | unset | no | — | **preview** (`--dry-run` default true) |
| human, applying | unset | no | `--dry-run=false [--allow-destroy]` | **apply** [+ destroy] |

- **defer**: at early boot the pools the datasets live on are not imported yet.
  `fsflip` logs and exits 0; `clan-destiny-fsflip.service` (ordered
  `After=zfs-import.target`) does the work once the pools are up.
- The create/mount/update path and the deletion lifecycle are now **orthogonal**:
  the former runs on every non-defer invocation; the latter only when
  `--allow-destroy` is set (the reaper timer).

### `fsflip-validate-config`

Recognizes only `--config`. Validates the config without inspecting or touching
the system. Exposed as `lib.getExe' pkg "fsflip-validate-config"`.

### Exit codes

- `0` — success.
- `75` — `EX_TEMPFAIL`: a **transient** condition (a configured pool not
  imported, a busy unmount, a lock-acquisition timeout). Non-fatal: the activation
  snippet maps it to success and the reaper timer (with
  `SuccessExitStatus=75`) converges later.
- `78` — `EX_CONFIG`: invalid configuration. Fatal.
- `1` — any other / unexpected error. Fatal.

## Configuration

The config is produced by the NixOS module `fsflip.nix` (this directory; lives
at `@clan-destiny//library/nix/nixosModules/fsflip.nix`) by serializing a
curated subset of `config.clan-destiny.fsflip` to JSON, written to
`/etc/clan-destiny-fsflip.json` via `environment.etc`. The schema is a subset of
disko's for easy migration.

You declare only the **leaf** datasets in `clan-destiny.fsflip.zfs.datasets`; the
module **auto-derives** the intermediate ancestor (container) datasets and
serializes them alongside the leaves, so the on-disk JSON below — the wire format
`fsflip` actually reads — lists every dataset the service manages. See
[Parent-container auto-expansion](#parent-container-auto-expansion).

```jsonc
{
  "destroyGracePeriod": "90d",
  "zfs": {
    "datasets": {
      // keyed by fully-qualified <pool>/<dataset>
      // auto-derived container for the leaf below: never mounts (mountpoint=none),
      // so it cannot shadow an existing /stash/volumes directory. Not declared
      // by the operator — emitted by the module.
      "jellicent-storage/volumes": {
        "mountpoint": null,
        "destroyNow": false,
        "options": { "mountpoint": "none" },
        "inheritOptions": [],
        "unsetOptions": []
      },
      "jellicent-storage/volumes/backups": {
        "mountpoint": "/stash/volumes/backups", // or null
        "destroyNow": false,
        "options": {
          "recordsize": "1M",
          "com.sun:auto-snapshot": "true"
          // "net.clan-destiny.fsflip:deleted_at": "2026-06-22"
        },
        "inheritOptions": [],
        "unsetOptions": []
      }
    }
  }
}
```

Field semantics:

- **`destroyGracePeriod`** (global): how long to wait past a dataset's
  `deleted_at` before destroying it. A positive integer suffixed with `s`, `m`
  (minute), `h`, `d` (day) or `w` (week). `d`/`w` are unsupported by the stdlib
  `time.ParseDuration`, so `fsflip` has a tiny parser. Single fleet-wide value;
  no per-dataset override (use `destroyNow`).
- **`mountpoint`**: non-null → `fsflip` **owns the mount**: it sets the ZFS
  `mountpoint` property and `canmount=on`, and mounts the dataset. Null →
  `fsflip` **does not touch `mountpoint` or `canmount` at all**. This is the
  hands-off case; container or `fileSystems`-owned datasets express their intent
  explicitly through `options` instead — `options.canmount = "off"` (or
  `options.mountpoint = "none"`) for a pure container, `options.mountpoint =
  "legacy"` for a `fileSystems`-mounted dataset. fsflip does **not** rely on the
  parent dataset's mountpoint being `legacy`.
- **`destroyNow`**: bypass the grace period (requires `deleted_at`). The only
  sanctioned immediate-destroy path; a stale `deleted_at` date alone never
  triggers immediate destruction.
- **`options`**: the ZFS property map `fsflip` is **authoritative for**.
  Pool-inherited properties (`encryption`, `keyformat`, `keylocation`) must be
  omitted. Set `net.clan-destiny.fsflip:deleted_at` (ISO 8601 date
  `2026-06-22`, or RFC 3339 timestamp) to schedule deletion.
- **`inheritOptions`** / **`unsetOptions`**: explicit property removal — the only
  way fsflip ever drops a property (it never prunes by absence; see
  [the non-pruning contract](#properties-the-non-pruning-contract)).
  `inheritOptions` reverts a property to its inherited/pool value; `unsetOptions`
  removes a (typically user) property. Both compile to `zfs inherit <prop>
  <name>` and are no-ops unless the property is currently `local`/`received`. A
  property may not appear in both `options` and one of these lists.

`fsflip-validate-config` rejects (exit 78): keys without a `<pool>/` prefix (or
with a leading/trailing `/`); non-absolute `mountpoint`; a non-null `mountpoint`
combined with `mountpoint`/`canmount` in `options`; an inherited pool key
(`encryption`/`keyformat`/`keylocation`) in `options`; unparseable `deleted_at`
or `destroyGracePeriod`; `destroyNow` without `deleted_at`; a property in both
`options` and `inheritOptions`/`unsetOptions`; and two datasets sharing the same
non-null `mountpoint`.

## Behavior

`fsflip` builds the desired state from the config, reads the current state from
ZFS, computes an ordered plan, then (unless dry-run) executes it under a lock.

**Planning is a pure function** `Plan(currentState, config, options) -> []op`;
execution runs the ops via a `zfs` runner. The planner does no I/O — the run
layer reads state and stamps `Now` before calling it — which keeps it fully
table-testable with a fake runner (see [Testing](#testing)).

**Ordering.** Datasets are sorted by their `<pool>/<path>` hierarchy: create and
update run **parents first**; the deletion lifecycle runs **children first**, so
a parent and child scheduled together converge in a single reaper run.

**Create** (dataset absent, not scheduled for deletion):

```
zfs create -u -p <name> -o <k>=<v> ...
# mountpoint != null: created with -o mountpoint=<path> -o canmount=on, then
# mounted explicitly (zfs mount <name>) since create order != mount order.
```

`-u` avoids auto-mount during creation; `fsflip` mounts explicitly afterwards
(idempotent). At boot, datasets exist before `zfs-mount.service` runs
`zfs mount -a`, which then becomes a no-op for them.

**Update** (dataset exists). Diffs compare the dataset's **effective** value
(`zfs get -H -p -o property,value,source`) against the config:

- a managed (`options`) mutable property whose effective value differs →
  `zfs set <k>=<v> <name>`. A property already matching via inheritance is left
  inherited rather than forced local.
- a **creation-time-only** property differs → **warn, do not fail**. The
  immutable set: `encryption`, `keyformat`, `casesensitivity`, `utf8only`,
  `normalization`, `volblocksize`, `pbkdf2iters`, `pbkdf2salt`.
- a property named in `inheritOptions`/`unsetOptions` that is currently
  `local`/`received` → `zfs inherit <k> <name>`.
- `mountpoint != null` and the live `mountpoint`/`canmount` differ → set them;
  not mounted → mount it.

### Properties: the non-pruning contract

**`fsflip` is authoritative only for the exact `(dataset, property)` pairs in its
config.** It sets the keys in `options`, and reverts/removes only the keys named
in `inheritOptions`/`unsetOptions`. It **never enumerates a dataset's existing
properties to prune ones absent from the config.** The property space of a
dataset is shared with other tools — a backup-orchestration service, replication
(`zfs recv`), `com.sun:auto-snapshot`, disko — and silently clobbering their
properties would be a bug. Absence from the config means "not mine," not
"remove." Intentional removal is always opt-in via `inheritOptions`/`unsetOptions`.

**Delete** (`deleted_at` set; the config is the **authoritative source** — the
live `net.clan-destiny.fsflip:deleted_at` property is written for `zfs get`
visibility but never read for decisions). The lifecycle runs **only** under
`--allow-destroy` (the reaper timer); other runs skip scheduled datasets
entirely and never recreate a destroyed one:

1. `zfs set canmount=noauto <name>` (so it will not auto-mount on the next boot);
2. attempt unmount — non-fatal if busy (transient, retried next run);
3. when `now >= deleted_at + destroyGracePeriod` (or `destroyNow`):
   - **refuse** (warn + skip) if the dataset has child **filesystems/volumes**,
     or any of its snapshots has a **clone** elsewhere;
   - otherwise destroy the dataset's **snapshots**, then the dataset itself with
     a plain `zfs destroy <name>` — **never `-r`/`-R`**. A child filesystem that
     raced in between the refuse-check and the destroy makes `zfs destroy` fail
     loudly rather than being silently removed; a clone elsewhere blocks it.

A destroyed-but-still-configured dataset (its config entry still carries
`deleted_at`) is **not** recreated; the operator removes the config entry
afterwards.

**Datasets present on the system but absent from the config are ignored** — never
destroyed (logged at debug level). Deletion is always opt-in via `deleted_at`.

**Unavailable pools.** A configured dataset whose pool is not imported is skipped
non-fatally and reported via exit `75` (silently expected only at early boot,
which exits before planning). `fsflip` never imports or creates pools.

**Locking.** When mutating (`--dry-run=false`), `fsflip` acquires `flock` on
`/run/clan-destiny-fsflip.lock` before touching ZFS, with a bounded wait so a
`switch`-time activation run and the reaper serialize rather than race; on
timeout it logs and exits `75`. Dry runs take no lock.

## NixOS integration (`fsflip.nix`)

Two systemd services, a timer, an activation hook, and assertions, gated on
`cfg.zfs.datasets != {}`. `fsflip` owns all context detection, so the module
needs no per-caller logic — no `case` statement, no `NIXOS_ACTION` injection.

- **`clan-destiny-fsflip.service`** — `Type=oneshot`,
  `ExecStart = fsflip --dry-run=false` (no `--allow-destroy`), ordered
  `After=zfs-import.target`, `Before=zfs-mount.service local-fs.target`,
  `WantedBy=zfs.target`. Runs at boot once the pools are imported: create +
  mount + update, **never destroy**. `SuccessExitStatus=75`. Must set
  **`DefaultDependencies=no`** (and restore `Before/Conflicts=shutdown.target`):
  a normal service implicitly gets `After=sysinit.target`, which is itself
  `After=local-fs.target`, so ordering this `Before=local-fs.target` with default
  deps forms an ordering cycle (`fsflip → local-fs → sysinit → fsflip`) and
  systemd drops `local-fs.target`, dumping the host into emergency mode. This is
  the same structure `zfs-mount.service` uses. `/nix` and `/etc` are available
  this early because they are mounted in stage 1 (initrd), and the pool is up via
  `After=zfs-import.target`.
- **`clan-destiny-fsflip-reap.service`** — `Type=oneshot`,
  `ExecStart = fsflip --dry-run=false --allow-destroy`, ordered
  `After=zfs-import.target`. The **only** unit that destroys. Driven solely by
  the timer (not wanted by any boot target). `SuccessExitStatus=75`. **No
  `RemainAfterExit`**: a timer's `systemctl start` is a no-op on a unit still
  marked active, which would stop the timer from re-running it.
- **`clan-destiny-fsflip.timer`** — `OnActiveSec=12h`, `OnUnitActiveSec=1d`,
  `Persistent=true`, `RandomizedDelaySec=1h`, `Unit=clan-destiny-fsflip-reap.service`.
- **`system.activationScripts.clan-destiny-fsflip`** — `deps = [ "etc" ]`,
  `supportsDryActivation = true`, body runs `fsflip --dry-run=false` and treats
  exit `75` as non-fatal (so a transient condition never fails a rebuild) while
  re-raising any other non-zero status into the activation's `ERR` trap. On
  `switch`/`test` `fsflip` creates+mounts synchronously; on `dry-activate` (which
  runs the separate dry-activation script — hence `supportsDryActivation`) it
  previews; at real boot it defers to the unit.

**Assertions** (cheap, structural — deeper checks are in
`fsflip-validate-config`):

1. no dataset with a non-null `mountpoint` also appears as a `fileSystems` entry
   with `fsType = "zfs"` (double-mount);
2. no dataset with a non-null `mountpoint` also sets `mountpoint`/`canmount` in
   `options` (two owners for one property);
3. no two datasets share the same non-null `mountpoint`.

### Parent-container auto-expansion

ZFS requires every intermediate ancestor dataset of a leaf to exist before the
leaf can be created (`pool/a/b/c` needs `pool/a` and `pool/a/b` as datasets; the
existing `/stash/volumes` *directory* does not satisfy this — a directory is not a
dataset). Rather than make the operator declare each container by hand, the module
**derives them**: for every declared leaf it expands the ancestor chain (excluding
the pool root and the leaf) into entries with `mountpoint = null` (the field, so
fsflip leaves the *native*-mount path alone) and `options.mountpoint = "none"`, and
merges them into the serialized config (declared datasets win over derived ones).
So the operator declares only the leaf — with its native `mountpoint` — and the
module fills in the containers.

`mountpoint = none` is the load-bearing choice: such a dataset has no mountpoint
and can **never** mount, so a derived container can never shadow an existing
directory at the same path (e.g. the populated `/stash/volumes` directory living on
the `stash` dataset). It is preferred over `canmount = off` because it is
deterministic (it does not depend on what mountpoint the container would otherwise
inherit) and because `mountpoint` **is** inherited — unlike `canmount`, which is
per-dataset and never inherited — so any descendant created under a container is
also unmountable by default. Only the leaf carries a native `mountpoint` +
`canmount = on` and is mounted.

**Safety — never touch a pre-existing dataset.** A derived container must not be
emitted for a dataset that already exists and is owned elsewhere: if it were, the
planner would reconcile `mountpoint = none` onto that live dataset (via `zfs set`),
changing its mountpoint and unmounting it on the next boot. The module therefore
excludes from expansion any ancestor that is already a `fileSystems`-mounted ZFS
dataset (`legacyZfsDevices`). This is sound precisely because every machine here
runs `disko.enableConfig = false`, so every pre-existing dataset is mounted through
a `fileSystems` entry and is thus visible to the exclusion. A dataset that existed
but was neither declared nor in `fileSystems` would be mis-expanded — that does not
occur under the current convention, but is the assumption to revisit if it changes.

Two ZFS facts underpin why this lives in the Nix layer rather than relying on
`zfs create -p` at runtime: (1) `-o` on `zfs create -p` applies only to the named
leaf — the `-p`-conjured parents get *inherited* properties (an inherited
mountpoint, `canmount = on`), which is exactly the shadow-prone case; and (2) `zfs
create` never modifies an existing dataset (`-p` makes it a silent no-op, without
`-p` it errors), so a `create` could never *enforce* `mountpoint = none` on a
parent anyway. Declaring the containers explicitly (here, generated) routes them
through the planner's normal create-if-absent / `zfs set`-if-present
reconciliation, which the
[non-pruning contract](#properties-the-non-pruning-contract) keeps safe. The
serialized config still names every dataset `fsflip` will touch, so the audit and
validation story is unchanged.

### Consumer ordering

Because fsflip-mounted datasets have no NixOS `.mount` unit, services needing
those paths order **`After=zfs-mount.service`** (and `Wants=` it). This is the
standard ZFS-on-NixOS sync point and the right choice here: `zfs-mount.service`
is a `oneshot`, and fsflip is ordered `Before` it, so at boot the chain is
fsflip (create+mount) → `zfs-mount.service` (`zfs mount -a`, a no-op) → consumer.
Depending on `zfs-mount.service` is therefore equivalent to depending on fsflip
at boot, but decouples consumers from this service.

Do **not** order consumers `After=zfs.target`: `zfs.target` only `Wants` its
members with no ordering, so it is not a reliable barrier that mounts are done.
And remember this is *ordering*, not a *requirement* — see the
[owner-selection rule](#scope). The one residual gap is a dataset the **reaper
timer** creates between boots (e.g. its pool was unavailable at the `switch`):
`zfs mount -a` already ran, so such a dataset is mounted by fsflip itself but a
boot-time consumer has already started — inherent and rare.

## Nix packaging — `@destiny-core//library/go/fsflip`

This is the first Go module in `@destiny-core`; it follows the per-project
layout (`library/<lang>/<project>/` with its own `flake-module.nix` + `.envrc`).

- **`package.nix`** — a `callPackage`-able function returning the
  `pkgs.buildGoModule` derivation, with a pinned `vendorHash` for the test-only
  `testify` dependency. `subPackages` is left unset so `go install ./...` builds
  both `cmd/` binaries while the `checkPhase` runs `go test ./...` over the whole
  module; `wrapProgram`s both with `zfs` (and `util-linux`) on `PATH`; sets
  `meta.mainProgram = "fsflip"`.
- **`flake-module.nix`** — imported from `flake.nix`; does the `callPackage`,
  exposes `packages.fsflip`, registers the NixOS VM check under
  `checks.fsflip`, and defines an `fsflip` devShell (`go`, `gopls`,
  `golangci-lint`, `zfs`). Add `programs.gofmt.enable = true;` to the root
  `treefmt`.
- **`nixos-tests.nix`** — the `pkgs.testers.runNixOSTest` check (below).
- **`.envrc`** — `source_up; watch_file flake-module.nix package.nix;
  use flake .#fsflip`.

### Project layout

```
library/go/fsflip/
├── .envrc
├── flake-module.nix
├── package.nix
├── nixos-tests.nix
├── go.mod
├── go.sum
├── cmd/
│   ├── fsflip/main.go                  # flags, real runner/observer, exit
│   └── fsflip-validate-config/main.go  # load + validate, exit 78 on error
└── internal/
    ├── config/                         # JSON model + parse + Validate (one file)
    │   ├── config.go
    │   └── config_test.go
    ├── zfs/                            # Runner/Observer interfaces + types
    │   ├── zfs.go
    │   ├── exec.go                     # real impl via os/exec
    │   └── fake.go                     # in-memory fake for tests
    ├── plan/                           # the pure planner (heart of the program)
    │   ├── plan.go
    │   ├── topo.go
    │   └── plan_test.go
    └── fsflip/                         # run loop: context detection, ExitCode, flock
        ├── run.go
        └── lock.go
```

Four `internal` packages: `config` and `zfs` are leaf data/seam packages with no
inter-dependency; `plan` (pure) imports `config` + `zfs`; `fsflip` (the run loop)
imports all three. `config` stays its own package — `plan` imports its types, so
folding it into `fsflip` (which imports `plan`) would cycle.

## Testing

The pure planner is tested in isolation with a fake `zfs` runner; only the real
wiring needs a VM. Table tests follow the `vref-reviewers` idiom: a
`map[string]struct{...}` keyed by a descriptive sentence, iterated with `t.Run`;
`func` case fields returning `(value, cleanup)`; an `expectedError string` field
checked with `require.EqualError`; `require` for arrange, `assert` for verify;
zero-value-as-expected on negative cases. (`testify` is the one allowed non-stdlib
test dependency; the *production* code stays stdlib-only.)

**Unit / table tests**

- `config.Validate` — accepts a valid config; rejects each of: key missing
  `<pool>/`, leading/trailing `/` in key, non-absolute `mountpoint`, non-null
  `mountpoint` + `mountpoint`/`canmount` in `options`, inherited pool key in
  `options`, bad `deleted_at`, bad `destroyGracePeriod`, `destroyNow` without
  `deleted_at`, a key in both `options` and `inheritOptions`/`unsetOptions`,
  duplicate non-null `mountpoint`.
- `config.ParseDuration` — `s`/`m`/`h`/`d`/`w`; rejects empty, missing unit,
  bad number, unknown unit, negative.
- `config.ParseDate` — ISO date and RFC 3339; rejects garbage.
- `plan.topoSort` — parent-before-child ordering; deletion reverse ordering.
- `plan.Plan(state, config, options) -> ops`:
  - create (absent dataset) with and without a native `mountpoint`;
  - update: mutable property differs → `set`; effective value already matches via
    inheritance → no `set`;
  - immutable property differs → `warn`, no `set`;
  - `inheritOptions`/`unsetOptions`: emit `inherit` only when `local`/`received`,
    no-op when already inherited;
  - **non-pruning**: a property present on the dataset but absent from the config
    is left untouched;
  - mount: not mounted + `mountpoint != null` → `mount`;
  - deletion grace not-yet-elapsed → wind-down only (`canmount=noauto`, unmount);
  - deletion elapsed / `destroyNow` → destroy;
  - refuse-on-children, refuse-on-clones;
  - deletion lifecycle suppressed when `AllowDestroy=false`;
  - scheduled dataset is never (re)created; destroyed-and-still-configured is not
    recreated;
  - pool not imported → transient-skip op;
  - dry-run / `dry-activate` forcing produces a plan but the executor mutates
    nothing.

**NixOS VM test** (`nixos-tests.nix`, `pkgs.testers.runNixOSTest`, registered as
`checks.fsflip`): a node with `boot.supportedFilesystems = [ "zfs" ]` and
`networking.hostId`; in `testScript`, `zpool create` on a scratch disk, write the
config, then drive `fsflip` simulating each caller via `NIXOS_ACTION`:

- `NIXOS_ACTION=switch fsflip --dry-run=false` → datasets created and mounted; a
  dataset with a past `deleted_at` is **not** destroyed;
- `NIXOS_ACTION=dry-activate fsflip --dry-run=false` → no changes;
- `fsflip --dry-run=false --allow-destroy` → a dataset past its grace (or
  `destroyNow`) is destroyed; one with a child or a clone is refused;
- `--allow-destroy` ignored when `NIXOS_ACTION` is set (belt-and-suspenders);
- immutable-property drift → warning, run still succeeds;
- the flock is held during mutation.

## Cleanup

The stale `@destiny-config//config/zfs-datasets.fsflip.nix` (the old `add`/
`delete` list shape, unconsumed) is removed in favor of this module.
