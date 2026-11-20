<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 8. Evaluation

This section specifies how a pushed reference becomes facts about each
machine: the service that evaluates it, the invocation and its deadlines,
the record store the signer reads, what crosses the socket, and how a
failure is reported.

The implementation is in two repositories:

| Part | Where |
|---|---|
| the NixOS module of the service | clan-destiny, `library/nix/nixosModules/ci/clan-evaluator.nix` |
| the git credential and the git environment | clan-destiny, `library/nix/nixosModules/ci/git-credential.nix` |
| the service and its client | destiny-core, `library/python/buildbot/evaluator/` (package `clan_destiny.buildbot.evaluator`) |
| the messages, the record store, the peer check, the reference resolution | destiny-core, `library/python/buildbot/common/` (`protocol/evaluator.py`, `wire.py`, `records.py`, `peers.py`, `refs.py`) |
| the evaluation step of the master | destiny-core, `library/python/buildbot/master/clan_destiny/buildbot/master/steps/nix/eval.py` |

## 8.1 The evaluator

Evaluation is its own service, `clan-destiny-evaluator`, under its own
uid on the build host, `wks-sfo-wintermute`. It is socket-activated,
resident, and exposes one operation: "evaluate the reference `R` for
these machines". It resolves `R` to a commit itself, evaluates that
commit, runs the vars gate of §11 over it, writes what each machine
evaluates to into a record store, and streams one message per machine
back to the caller.

Invariants: I-12 (§18).

**It holds no key and decides nothing, and it is believed for one fact.**
It refuses no reference for belonging to someone else. Nothing it says
decides who may deploy what: the signer still selects the policy from the
reference against its own table and resolves it itself (§7.4), and a
target still refuses a closure no key it accepts has signed (§12.4). What
the signer does take from it is the record (at commit C, machine M is
path P, §7.2), and that fact is checkable by re-deriving it.

It is separate from the signer for one reason: evaluation runs the
pushed tree. Evaluation is pure, and nothing here grants it code
execution, but a defect in the evaluator that let a tree escape would run
code that the person who pushed it wrote. Doing that in the process that
can read a signing key puts the key one `open()` away from that code,
whatever the file's mode, because the mode admits the owner and the owner
is what is running. A separate uid removes the path, and a separate host
removes it further: the signer is not on this host at all (§7.7). §7.2
states what the separation costs.

One uid evaluates every reference, so an escape persists. What the
evaluator's uid can write outlives one evaluation: its cache directory,
its state directory (the logs and the garbage collection roots), the
record store, and any process that leaves the evaluation's process
group. An escape during one owner's evaluation can therefore shape the
next evaluation of `wip`, which the signer signs with the administrator
key. That is accepted in §16.6 for as long as the administrator is the
only person who can push a branch the evaluator evaluates; a per-run
sandbox is the condition for onboarding an owner (§16.6, §20.3). What is
done is cheap and is in §8.4: nothing nix or git reads as configuration
is writable by this uid, so a foothold that survives has to be in one of
those writable places and not in a configuration file. §20.11 is the
procedure that clears them after a suspected escape.

The master drives it through the worker, not from its own process: the
socket is on the build host, and the evaluation step (`EvalJobs`, step
name `nix-eval-jobs`) is a shell step over the client program
`clan-destiny-eval-jobs` (§9.4). The client and the service are in one
package, and the worker module puts that package on the worker's `PATH`
when the evaluator is enabled on the host.

## 8.2 What is evaluated, and why it is not scoped

**Every machine this clan builds, on every push, whoever pushed it.**

Evaluation needs no signature and produces nothing that can be
activated. A person who changes a machine's configuration should learn
whether it evaluates and whether it builds, and the person whose change
breaks a machine they do not own should learn that too. So there is one
evaluation builder, fleet-wide (§9.3), and nothing narrows the machine
list except the buildable set of §3.5: the list is `machines_of()` in
the master's `codebases/clan_destiny/factories/eval.py`, every machine
the ownership table marks as built.

What that costs is bounded by cache status. A machine the change did not
affect reports `cacheStatus = local`, and its build is a validity query
and a garbage collection root (§9.1), so the real cost of a fleet-wide
evaluation is the evaluation itself plus the builds the change actually
propagates to. The evaluation is the fixed part, and it is paid once per
push either way.

The gate is signing and deployment, not evaluation. A machine
outside the pushed reference's signing policy is evaluated, is built,
and is then neither signed (§7.3) nor deployed (§12.4). That is the
whole of the scoping, and it is enforced by the two components that are
not the master.

Being outside a policy is not a failure, and the pipeline says so:
the sign step stops with a log naming the policy and the reference; the
copy, the root registration and the deployment trigger follow the
signature that was not produced and are skipped; and the machine's build
is green (§9.4). A fleet-wide evaluation would otherwise make an owner's
own push report one failure for each machine they do not own, which is
the scope of their policy reported as that many things going wrong.

The machine list still travels in the request. The evaluator reads no
fleet table, so the caller names the machines, and the request is
bounded and constrained (§8.7). A caller naming a machine this clan does
not build gets that machine evaluated; it gets no builder, no signature
and no deployment, so nothing follows from it.

## 8.3 The invocation

Invariants: L-1 (§18).

The evaluator runs (`evaluate.argv`):

    nix-eval-jobs \
      --flake '<repository>?ref=<ref>&rev=<resolved commit>&allRefs=1#nixosConfigurations' \
      --select '<the expression below>' \
      --apply 'd: { vars = d.clanDestinyVars; machines = d.clanDestinyMachines; }' \
      --workers <n> --max-memory-size <mib> \
      --gc-roots-dir <gcRootsDir>/<resolved commit> --check-cache-status

The flake reference is built by `refs.flake_url`, which every service
uses, because two different URLs for one commit can give two different
trees. `allRefs=1` is required: without it nix fetches the commit by its
id, which `git-upload-pack` refuses unless the repository sets
`uploadpack.allowReachableSHA1InWant`. With `ref`, nix does not ask the
remote for `HEAD`.

The `--select` expression has one line for each machine asked for:

    c: let
      mkJob = machine:
        if !(c ? ${machine}) then throwAbsent machine else
        let cfg = c.${machine}.config;
        in cfg.system.build.toplevel // {
          clanDestinyVars = getVarsMetadata cfg;
          clanDestinyMachines = builtins.attrNames c;
        };
      machines = [
        "<machine>"
        ...
      ];
      throwAbsent = machine:
        throw "clan-destiny-evaluator <token>: ${machine} is not in nixosConfigurations";
      getVarsMetadata = cfg:
        <guarded vars metadata of cfg>;
    in builtins.listToAttrs (
      map (name: { inherit name; value = mkJob name; }) machines
    )

**The expression is a template file.** Its source is `select.nix.in`,
a data file of the evaluator package, with `@name@` placeholders for the
two attribute names, the machine list, the message of `throwAbsent` and
the vars metadata. `evaluate.select_expression` fills it with
`clan_destiny.common.substitute.all` (destiny-core,
`library/python/common/clan_destiny/common/substitute.py`). That function
gives a meaning to `@name@` only, so the braces and the `${}` of Nix need
no escape, which an f-string, `str.format` and `string.Template` would
each require; a value of several lines keeps the indentation of the line
of its placeholder, which is what puts each machine name on its own
line. A placeholder with no value stays in the result, and the function
does not detect it.

| Flag | Why |
|---|---|
| `--flake` | the resolved commit of the one repository, under `nixosConfigurations` |
| `--select` | the machines asked for, each toplevel extended with its vars metadata and with the machine names of the commit |
| `--apply` | hands the two additions of each job back as its `extraValue` |
| `--workers`, `--max-memory-size` | the budget below |
| `--gc-roots-dir` | the per-commit roots of §10.5 |
| `--check-cache-status` | `cacheStatus` and the arrays of the independence check (§9.2) |

`--select` transforms the evaluation root before traversal. It is
required: recursion follows `recurseForDerivations`, not
`recurseIntoAttrs`, and only the top level recurses unconditionally
(nix-eval-jobs: `collectAttrsForRecursion` (`src/worker.cc:229-250`)),
so `nixosConfigurations.<machine>` is never descended into.

**The vars metadata rides on the toplevel.** The vars gate of §11 needs
each machine's generators, and evaluating them separately would be a
second evaluation of every machine's module system. Instead each
toplevel is extended with `//`, which keeps `type`, `drvPath` and the
outputs, so the job is the same derivation with the same path:
`Drv::fromPackageInfo` (`src/drv.cc:113-124`) reads `drvPath` from the
attribute. `--apply` runs on each derivation the traversal finds, in
`processDerivation` (`src/worker.cc:252-273`), and returns the added
attributes as `extraValue`, which the cache status resolver passes
through unchanged: `adl_serializer<Response>::to_json`
(`src/response.cc:91-92`).

The configuration the metadata reduces has already been forced to
produce the toplevel, in the same worker, so the cost is the
serialisation. The metadata is guarded with `tryEval` over `deepSeq`
(§11.3), so a `throw` in a machine's generators costs that machine its
verdict and not its closure. At nix-eval-jobs 2.35.4, a derivation
extended this way gives a job with the same `drvPath` as
`nix-instantiate` and the `extraValue`, with `--check-cache-status` on.

**The machine names of the commit ride there too.**
`clanDestinyMachines` is `builtins.attrNames` of the evaluated output:
the names and not the configurations, so it forces nothing that the
traversal did not already force. It is on every job because a job is
the only thing nix-eval-jobs returns a value for. The evaluator reads it
for one report (§8.7), and a run in which no machine evaluates has no
job to carry it.

**A machine the commit does not have is tested for.** `mkJob` throws a
fixed message, with a token, for a name that the output does not have,
and does not leave the name to fail as a missing attribute. §8.9 says
how the evaluator reads that message and why it carries a token.

**The expression is laid out for the errors it produces.** Nix quotes,
for each frame of a trace, the source line of the frame with the line
before it and the line after it: `Pos::getCodeLines` (nix,
`src/libutil/position.cc:11-30`), printed by `printCodeLines`
(`src/libutil/error.cc:90-118`). The source of this expression is the
`--select` text, and an error in one machine has two frames in `mkJob`.
The text of an error has about three and a half kilobytes on the wire
(§8.7, §13.6). So each part of `mkJob` and each machine name is a
short line, and the body of `getVarsMetadata`, which is one line of
about five hundred characters, is not next to a line of `mkJob`. Written
as one line, the expression is quoted whole at each frame, about six
kilobytes for nine machines, and the cause of the error, which nix
prints last, does not reach the build.

The invocation is pure without a flag for it. nix-eval-jobs locks with
`updateLockFile = false`, `useRegistries = false` and
`allowUnlocked = false`, in `MyArgs::lockFlags` (`src/eval-args.hh:42-45`),
and `main` (`src/nix-eval-jobs.cc:595-601`) sets `pure-eval` unless
`--impure` is given, so the evaluation is of the commit and its lock
file and of nothing the network or a registry adds. The run's one other
call that reads the flake, `nix flake metadata` (§8.5), is run with
`--no-update-lock-file --no-use-registries` for the same reason.

The machine names are interpolated into a Nix expression without
escapes. What makes that safe is the `MachineName` constraint on the
request (`wire.MachineName`), which admits only
`^[a-z][a-z0-9-]{0,63}$`.

`--force-recurse`, which buildbot-nix uses
(`buildbot_nix/nix_eval.py:247-271`), is not used. It descends into
`config` and `options` and produces an unusable attribute set for a NixOS
configuration.

`--apply` is not a substitute for `--select`. It decorates each derivation
that the traversal already found with an `extraValue` field, and cannot
perform the traversal.

`--workers` is the `workers` option of the module, whose default is 8,
the processor count of the build host. Each machine is an independent
attribute, so workers are useful only across machines; a single machine
evaluates no faster. `--max-memory-size` is the `maxMemorySizeMib`
option, 4096 by default. `workers * max-memory-size` is one global
budget: a worker over its share restarts after its job, and a worker
that blows the budget is killed and its attribute retried alone.

The configuration carrying all of this is a JSON file with camel case
names, rendered by the module with the package's `writeConfig`
(`passthru` of `library/python/buildbot/evaluator/package.nix`), which
validates it at build time with `clan-destiny-evaluator --config <file>
validate-config`. The model is `config.Config`; it refuses an unknown
field. The service reads the file as a systemd credential, through
`CLAN_DESTINY_EVALUATOR_CONFIG`, so that it cannot be pointed at another
path.

| Field | Meaning |
|---|---|
| `repository` | what every reference is resolved against: `repository` of `library/nix/ci/ownership.nix`. A request cannot give it |
| `flakeAttr` | `nixosConfigurations` |
| `nonMachinesPattern` | the names of `flakeAttr` that are not machines (§8.7): the `nonMachinesPattern` option of the module, whose default is `nixos-installer-.*` |
| `workers`, `maxMemorySizeMib` | the budget above |
| `gcRootsDir` | `/var/lib/clan-evaluator/gcroots`; the per-commit roots of §10.5 are in `<gcRootsDir>/<commit>`, kept with the commit's record (§8.6) |
| `stateDir` | `/var/lib/clan-evaluator`; the per-commit standard error logs (§8.9) are in `<stateDir>/logs` |
| `recordsDir`, `recordsKept`, `recordsMax` | §8.6 |
| `peerUsers` | the accounts that may connect (§8.4) |
| `lsRemoteTimeoutSec`, `sourceTimeoutSec`, `evaluateTimeoutSec`, `requestTimeoutSec`, `graceSec`, `deadlineSec` | the deadlines below |
| `inhibitSleep` | §6.4 |

The memory budget covers the vars metadata too: it is evaluated inside
each machine's own job, in nix-eval-jobs' workers, and the evaluator's
Python applies the gate's rules to the result without evaluating
anything.

`clan-destiny-evaluator` has three subcommands: `serve`, which the unit
runs; `validate-config`; and `resolve <ref>`, which prints the commit a
reference points at in the configured repository and evaluates nothing.

### One deadline, and the two derived from it

`nix-eval-jobs` has no timeout option of any kind. The evaluator
imposes its own, and every timeout in the chain is a constant of
`library/nix/nixosModules/ci/clan-evaluator.nix` (`timeouts`), not an
option. The module exports them unconditionally as
`config.lib.clan-destiny.ci-clan-evaluator.timeouts`, so the master
module reads the same values on another host and no two of them can
disagree:

| Figure | Where | What it bounds | Value |
|---|---|---|---|
| `requestTimeoutSec` | the evaluator | a peer that connects and sends nothing | 30 |
| `lsRemoteTimeoutSec` | the evaluator | a `git ls-remote` against an unreachable server | 15 |
| `sourceTimeoutSec` | the evaluator | `nix flake metadata`, which fetches the tree | 600 |
| `evaluateTimeoutSec` | the evaluator | the `nix-eval-jobs` process, killed by a watchdog | 7200 |
| `graceSec` | the evaluator | each of SIGTERM and SIGKILL, before the next | 60 |
| `deadlineSec` | the evaluator | the whole answer: `lsRemoteTimeoutSec + sourceTimeoutSec + evaluateTimeoutSec + 2 * graceSec` | 7935 |
| `clientTimeoutSec` | `clan-destiny-eval-jobs`, as `--timeout` | the whole answer, from the caller's side | `deadlineSec + 60` |
| `stepMaxTimeSec` | the orchestrator | the step, as `maxTime` | `clientTimeoutSec + 60` |

The vars gate adds no figure. Its metadata is evaluated inside the
machines' own jobs (§8.3), so its cost is inside `evaluateTimeoutSec`;
what the evaluator does with it is a handful of file reads per record
and, once the run is complete, a comparison of what is already in
memory, which are milliseconds against a `graceSec` of a minute.

The order is what makes each failure say why. The evaluator answers with
a `failure` inside its deadline; a client whose evaluator has stopped
answering gives up after that and says so; and `maxTime` covers the case
where neither answers, which would otherwise hold the `nix-eval` lock of
§8.10 for ever. The evaluator checks that `deadlineSec` covers the sum it
bounds (`Config._deadline_covers_the_work`), so an edit to one figure
that is not carried to the deadline fails `validate-config` rather than
a run. The master's settings check that `stepMaxTimeSec` is longer than
`clientTimeoutSec`.

The client's figure is a deadline on the whole answer, and not a
timeout on each read: an evaluator that wrote one record an hour would
otherwise hold the step for as long as it kept writing. The step itself
sets buildbot's silence timeout to none, because the command writes
nothing until the first record, which can take longer than buildbot's
default of twenty minutes.

`evaluateTimeoutSec` is sized on the cold figure of §3.2. One machine is
about twelve minutes with one worker, and the memory budget can
serialise the workers, so the worst case for the fleet is about an hour
and a half; two hours covers it. `sourceTimeoutSec` is separate from
`lsRemoteTimeoutSec` because the two calls are not the same size: one
lists references over the network, the other fetches a tree into the
store, and a budget sized for the first expires on the first clone of a
cold cache.

The evaluation timeout is a watchdog that kills the process group, and
not a deadline checked between output lines, because a process that has
hung emits no line to check on. `evaluate._terminate` sends SIGTERM,
waits `graceSec`, then sends SIGKILL and waits `graceSec` again. On
SIGTERM nix-eval-jobs stops its workers, so no `.drv` file stays half
written. The signals go to the group and not to the child, because the
child is `systemd-inhibit` (§8.4) and nix-eval-jobs is below it: a
nix-eval-jobs that outlived its parent would keep the pipe open and the
read would never end. The subprocess is started in a new session, so
the group holds the evaluation and nothing else. The same function runs
when the run ends for any other reason: a line that is not a valid
record, or a caller that closes the stream.

## 8.4 The service

Invariants: I-12 (§18).

Four objects, all declared by `clan-evaluator.nix` under
`clan-destiny.ci.clan-evaluator`:

- a system user `clan-evaluator` (§15.1), a member of `sleep-inhibitors`
  when `inhibitSleep` is set (§6.4), of `clan-destiny-ci` (§8.5), and of
  `nix.settings.allowed-users` (§5.4 applies to it identically): allowed
  and not trusted, so that the account cannot turn off the signature
  check;
- a socket unit `clan-evaluator.socket` on `/run/clan-evaluator/sock`,
  mode 0660, owner `clan-evaluator`, group `buildbot-worker`
  (`socketGroup`), in a directory at mode 0750 that a tmpfiles rule
  creates. Its `FileDescriptorName` is `clan-destiny-evaluator`, which
  is how the service finds the socket among those systemd passes
  (`clan_destiny.common.systemd.UnixStreamServer`);
- a service unit `clan-evaluator.service` with `User=clan-evaluator`, a
  `StateDirectory` (`/var/lib/clan-evaluator`, mode 0700) for the logs
  and the GC roots, and a `CacheDirectory` (`/var/cache/clan-evaluator`,
  mode 0700) for nix's caches. It is started at boot and not only on the
  first connection, so that a start-up failure shows at once;
- the configuration of §8.3.

The record store is a fifth directory, `/var/lib/clan-evaluations`,
outside the state directory because the state directory is at mode 0700
and the signer's account reads the records (§8.6). It is the only path
outside its own directories that the unit may write (`ReadWritePaths`).

The unit is hardened: `ProtectSystem=strict`, `ProtectHome=true`,
`PrivateTmp`, `PrivateDevices`, `NoNewPrivileges`,
`MemoryDenyWriteExecute`, `RestrictNamespaces`, `RestrictSUIDSGID`,
`ProtectProc=noaccess`, the kernel and control group protections, a
`@system-service` system call filter, and address families restricted
to `AF_INET`, `AF_INET6` and `AF_UNIX`. It restarts on failure.

**What nix and git write, and what they read as configuration.** At the
nix revision of §2, everything the evaluator's nix processes write for
themselves is under `getCacheDir()`:

| Written | Where (nix) |
|---|---|
| the git clones the fetcher keeps | `getCachePath` (`src/libfetchers/git.cc:38`) |
| the fetches into them, by `git` | `GitRepoImpl::fetch` (`src/libfetchers/git-utils.cc:735-751`) |
| the fetcher cache | `CacheImpl::CacheImpl` (`src/libfetchers/cache.cc:49`) |
| the evaluation cache | `AttrDb::AttrDb` (`src/libexpr/eval-cache.cc:78`) |
| the binary cache metadata | `NarInfoDiskCacheImpl::NarInfoDiskCacheImpl` (`src/libstore/nar-info-disk-cache.cc:94`) |

git writes into those clones and nowhere else. What they read as
configuration:

| Read | Where (nix) |
|---|---|
| the user's `nix.conf` | `nixUserConfFiles` (`src/libstore/globals.cc:163-181`) |
| the user registry | `getUserRegistryPath` (`src/libfetchers/registry.cc:109`) |
| `trusted-settings.json` | `trustedListPath` (`src/libflake/config.cc:34`) |
| git's global and system configuration | git itself |

So the unit sets:

| Variable | Value | Why |
|---|---|---|
| `XDG_CACHE_HOME` | `/var/cache/clan-evaluator` | the one place nix writes for itself |
| `NIX_USER_CONF_FILES` | `/dev/null` | no per-user `nix.conf`, so no setting, `plugin-files` included, is loaded into a later run |
| `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME` | an empty read-only store path (`pkgs.emptyDirectory`) | the registry and the trusted settings are read from nothing this uid can write |
| `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM` | `/dev/null`, `1` | no global or system git configuration: a `url.<base>.insteadOf` in one of them could send a request to another server |
| `GIT_SSH_COMMAND` | §8.5 | the credential, with `-F /dev/null` |

The three git variables come from `git-credential.nix`, as
`config.lib.clan-destiny.ci-git-credential.environment`, and the signer
runs its git commands in the same environment (§7.6).

`HOME` is not set, so it is the system user's `/var/empty`, which nobody
can write; nix accepts a home it does not own when it is the one in the
password database, and warns otherwise. What stays writable between
runs is the cache directory, the state directory and the record store,
and §16.6 records what that leaves.

One request at a time, by serving on the accepting thread
(`server.serve`, over `UnixStreamServer` and not its threading variant).
The memory budget of `workers * maxMemorySizeMib` is one global figure,
so two evaluations must not overlap, and the accept loop already says
that; a lock beside it would say the same thing twice. The
orchestrator's `nix-eval` lock (§8.10) is what keeps a second request
from being made at all, and a second connection waits in the listen
backlog rather than being refused. Because one connection is served at
a time, a peer that connects and sends nothing would block every
evaluation: the socket timeout is `requestTimeoutSec` until the request
is read, and `deadlineSec` after.

The peer check answers a question the socket's group cannot: the
group answers "which group", and `SO_PEERCRED` against `peerUsers`
answers "which account" (`peers.check`). `peerUsers` defaults to the one
account named like `socketGroup`. The check is worth its few lines
because a group is a fleet-wide table that gains members for reasons
unrelated to this design: an operator added to `buildbot-worker` to
debug a build would otherwise also gain the evaluator. The kernel fills
the credentials in at `connect` time, so the peer cannot lie about them.
It is not a defence against a compromised master, which already runs
commands as `buildbot-worker`, the account the evaluator accepts; it is
a check against a membership mistake. The accounts are resolved at
start-up (`peers.uids_of`), so that a name nobody created is a start-up
failure rather than a refusal of every request that reads like a bug in
the caller. `validate-config` does not resolve them, because a Nix build
does not have the user database of the host; it does refuse an empty
list.

The sleep lock goes around the `nix-eval-jobs` subprocess and never
around the unit (§6.4): when `inhibitSleep` is set, the command is
prefixed with `systemd-inhibit --what=sleep
--who=clan-destiny-evaluator --why='evaluating <commit>'`. The unit is
resident; a lock on it would be held for as long as the host is up.

## 8.5 Resolving the reference, and the credential it needs

Invariants: I-3 (§18).

The evaluator resolves the reference itself (`refs.resolve`):

    git ls-remote --exit-code <repository> <ref>

taking the commit of the line whose reference name column is exactly
`ref`, for the reason §7.4 gives: `git ls-remote` matches the end of
each name. No such line, more than one, or a value that is not forty
hexadecimal digits is a `ResolutionError`. A request names a full
reference only: `wire.RefName` admits `refs/heads/` followed by one to
two hundred characters of `[A-Za-z0-9._/-]`. The evaluator then reads
the store path of the flake source for that commit
(`evaluate.source_path`) with

    nix flake metadata --json --no-update-lock-file --no-use-registries \
      '<repository>?ref=<ref>&rev=<commit>&allRefs=1'

which the vars gate reads files from (§11.3), and reports that path on
every record, so that what was evaluated is named where each machine's
build can show it.

**Both calls need a git credential, and one is allocated.** The service
runs with `ProtectHome=true` and no home of its own, so nothing on the
host lends it one, and without these `git ls-remote` and
`nix flake metadata` would both fail on the first push. The credential
is declared by `library/nix/nixosModules/ci/git-credential.nix`
(`clan-destiny.ci.git-credential`), which the evaluator module and the
signer module both enable:

- one shared clan var, `clan-destiny-ci-git-key`
  (`ciGitKey` in `library/nix/ci/generators.nix`), holding an ed25519
  ssh keypair. Its private half is deployed to the build host and to the
  signer host at mode 0440, owned by root with group `clan-destiny-ci`
  (§15.8);
- a group `clan-destiny-ci` (the `group` option), whose members are
  `clan-evaluator` and `clan-signer-store` on the build host and
  `clan-signer` on the signer host (§15.1). The module declares the
  group with the generator, because an activation fails when the group
  of a secret does not exist;
- a gitolite read grant for that key on clan-destiny, destiny-core and
  destiny-config (§14.2): all three, because the second and third are
  flake inputs of the first and the evaluation fetches them;
- `GIT_SSH_COMMAND`: `ssh -F /dev/null -i <key> -o IdentitiesOnly=yes
  -o BatchMode=yes -o StrictHostKeyChecking=yes
  -o UserKnownHostsFile=<knownHostsFile>
  -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=<connectTimeoutSec>`.
  `knownHostsFile` defaults to `/etc/ssh/ssh_known_hosts` and is the
  only source of host keys, so a missing entry makes the connection fail
  (§7.7, §15.12); `connectTimeoutSec` defaults to 10. It is on the
  evaluator's unit, and in the script that is the signer's forced
  command (§7.6).

One credential serves every service, not one each. The capability is
identical for all of them (read these three repositories), so a key
per service would be a rotation cost with no separation behind it, and
that holds across the two hosts as well as on one. The capability
itself is small: `ls-remote` is a network call that lists references,
it executes nothing and fetches nothing, and every machine of the clan
and every machine owner can already read the same repositories
(§16.15). What stays separated is the signing key, which is per policy,
readable by one uid, and on the signer host alone.

## 8.6 The record store

One file per commit, `<commit>.json`, under `/var/lib/clan-evaluations`,
a directory the evaluator owns at mode 2750, group `clan-destiny-ci`
(the module's `signerGroup`), with each file at 0640. The setgid bit is
what puts a new record in that group; the explicit mode
(`records.RECORD_MODE`) is what makes it readable by that group, which
`clan-signer-store` is a member of. The signer reads a record through
that account's forced command, over its own key, from the signer host
(§7.5). A record (`records.Evaluation`) holds the commit, the source
path, a machine-to-path mapping, the references the commit was evaluated
through with the sequence of each, and the highest of those sequences.

Invariants: I-12, L-5, L-9 (§18).

It is keyed by the commit alone. A record is a fact about a commit
and the reference it was reached through is not part of that fact, so
two references at one commit share one record and every signing policy
reads the same directory. §7.5 states the consequence for policy.

It is pruned per reference. Each reference keeps the newest
`recordsKept` commits it was evaluated at, 30 by default, counted by the
store's own sequence and not by a clock, because the clock of the build
host can go back after a suspend; a record goes when no reference keeps
it. One count for the whole store would let a burst of pushes to an
owner's branch evict the record a build of `wip` is still waiting to be
signed against. Three rules complete it:

- a commit evaluated again through a reference becomes that reference's
  newest, so a re-run is not the first record the next push prunes. The
  first machine of a run takes the next sequence; the other machines of
  the run find the commit already the newest and do not change it;
- after every run the evaluator lists the remote's branches
  (`refs.list_heads`), and a reference the remote no longer has keeps
  nothing (`Store.forget_refs`): a signer resolving it would find
  nothing to sign for. A remote that cannot be listed skips this rule
  for that run and nothing else;
- the store as a whole holds at most `recordsMax` records, 200 by
  default, the oldest going first, which bounds how many branches' worth
  there can be. `recordsMax` lower than `recordsKept` fails
  `validate-config`.

A record file the store cannot read is not replaced silently: adding a
machine to it is an error, because a replacement would lose the machines
already in it. The pruning deletes it.

A commit's garbage collection roots and its log go with its record. The
roots nix-eval-jobs registers for each machine's derivations
(`--gc-roots-dir`) are kept after the run, because a machine's pipeline
may build hours behind its record and the build host collects garbage
whenever its free space runs low (§9.1); they are removed with the
record and not before, and a removal that fails is logged and tried
again after the next run. The retention runs after the answer is
complete and the write side of the stream is shut down
(`Handler._prune`), so it is no part of the deadline of §8.3.

**Each machine is written as its record arrives, before the line that
announces it.** This is the ordering the whole arrangement rests on. The
orchestrator triggers a machine's pipeline as that machine's record
arrives (§9.4) and asks for a signature as soon as that build finishes,
which happens while the rest of the fleet is still evaluating. A store
written when the run ended would therefore have the first signature
reach the signer before the fact it checks against existed, and the
refusal would be correct and inexplicable. Writing first is not an
optimisation; it is what makes checks 6 and 10 of §17 satisfiable at the
same time.

An aborted run therefore leaves fewer facts and no wrong ones. Each
record is individually derived from the commit it names, so a run that
`fatal` cut short has written true facts about the machines it reached.
What is incomplete is the list, and the list is what the caller is told
about (§8.9).

Each file is written to a temporary name and renamed into place, so a
reader never sees a half-written record. A machine's message is built,
and so checked against the protocol's constraints, before its record is
written, so a name or a path the protocol refuses is never on record.

## 8.7 What crosses the socket

Invariants: K-6 (§18).

The request is one message: `op = "evaluate"`, the protocol version
`v = 1`, a `ref` and a non-empty list of `machines`
(`protocol.evaluator.EvaluateRequest`). It refuses an unknown field,
because it comes from the untrusted side, and is at most 8 kilobytes. No
commit is sent.

A response carries what a later step reads and nothing else:

| Message (`kind`) | Carries |
|---|---|
| `job` | commit, source path, machine, derivation path, output path, cache status, the machine's vars verdict |
| `job-error` | commit, source path, attribute, error, `fatal`, `absent` |
| `evaluate-done` | commit, source path, job count, error count, the shared generators machines define differently, the machines of the commit that the caller did not ask for |
| `failure` | one error string, terminal |

A response ignores an unknown field, because the two ends can run
different revisions during a deployment; a field that a revision adds
has a safe default. The default of a `job` with no verdict is a verdict
whose gate did not run (`VARS_ABSENT`), which stops the deployment
(§11.6).

The reduction is deliberate. One nix-eval-jobs record with cache status
is about ninety kilobytes, dominated by `neededBuilds`: for one machine
of this clan under `.#nixosConfigurations`, one record is 89 kilobytes
with several hundred entries. Those arrays have exactly one reader, the
independence check of §9.2, and that check runs here, so they stop
here. Sending them on would put a megabyte of build log on the
orchestrator per run and give it nothing to do with it.

The cache status is information for the evaluation step's log and
decides nothing: the build step runs for every machine (§9.1), and
nothing else reads it.

The commit, the source path and the vars verdict are on every record
and not only on `evaluate-done`, because each record triggers one
machine's pipeline as it arrives and that pipeline deploys on its
verdict (§11.6). A value that arrived only at the end would arrive after
every build that needs it had already been scheduled. `evaluate-done`
repeats the commit and the source so that the completion message is
self-contained.

**Every message fits one line of a build log.** The client writes each
message it receives as one JSON line on its standard output, and
buildbot's log reader cuts a line longer than four kilobytes into parts
that do not decode, with no setting to change it. So `wire.MAX_LINE_BYTES`
is 4096 and every variable part has a budget inside it, counted in
encoded bytes because JSON writes a control character in six.

A verdict is a list of problems, or the reason the gate did not run.
The list has no natural length, so the problems are kept whole up to a
byte budget and the rest are counted in one closing entry
(`wire.clamp_items`); an item is never cut, because a part of an item
can mean something else. The full list is in the commit's log. The
shared generators that machines define differently are decided over the
whole run, so they travel on `evaluate-done`, clamped the same way; the
evaluation step reports them as WARNINGS with a `vars` log, and they
block no trigger (§11.5).

The text of an error has a budget for the same reason, and it keeps its
two ends. `wire.clamp_error` cuts a text over its budget to its start
and its end, in equal halves, with a note between them that counts the
removed characters (§13.6). Nix prints the cause of an error after its
trace, so a text cut to its start alone is a trace without its reason.

**`evaluate-done` names the machines of the commit that the caller did
not ask for.** The names are the `clanDestinyMachines` of a job (§8.3),
without the machines of the request and without the names that fully
match `nonMachinesPattern` (`Config.is_machine`). The pattern exists
because the evaluated output also holds configurations that are not
machines of the clan: the installer images of clan-destiny's
`flake.nix`, named `nixos-installer-<variant>`, are in
`nixosConfigurations` and in no ownership table. The pattern is a field
of the evaluator's configuration and is optional; with no pattern every
name is kept. The clan-destiny module always renders one: its
`nonMachinesPattern` option has the default `nixos-installer-.*`
(clan-destiny, `library/nix/nixosModules/ci/clan-evaluator.nix:129-139`),
so the evaluator does not send the names of the installer images. The
evaluation step then removes the machines the master knows (every row
of the ownership table, built or not) and reports the rest in an
`unknown` log with WARNINGS (§9.4). A configuration that is neither a
machine of the table nor covered by the pattern is thus reported on
every push.

These names are text from the evaluated commit. The field is therefore
not a `MachineName`; it is clamped to 512 bytes
(`MAX_UNREQUESTED_BYTES`), which the budget of the shared generators
gives up on this one line; and the caller puts it in a report and
nowhere else (§9.4).

Each message crosses the socket as one netstring (§13.12). A `failure`
carrying a nix trace therefore cannot be ended by anything inside it,
and a message cut short is reported as a truncated frame rather than as
a stream that stopped answering. The client accepts a response frame of
at most 64 kilobytes.

The field names are ours. A record crosses as this protocol's own model
and never as the object nix-eval-jobs wrote (§13.6).

## 8.8 Parsing

The output of `nix-eval-jobs` is JSON lines on standard output, which
is that program's framing and not this protocol's (§13.12). The
evaluator parses each line as it arrives, classifies it, records it and
forwards it; nothing accumulates the stream.

Invariants: L-9 (§18).

A record is classified **once**, in the evaluator
(`models.parse_record`), and the classification is: a record with an
`error` field is a failure, tested before anything else, because an
aggregate record carries `error` beside `drvPath`. The caller receives
the verdict, not the payload, so the two ends cannot disagree about it.

A line that is not JSON, or a record the models refuse, ends the run:
the evaluator stops the process group and answers with a `failure`.

Standard error is captured to a file and never merged with standard
output. NixOS module warnings are written there and would interleave
with the JSON. The `warnings` and `traces` fields of a record carry only
`builtins.warn` and `builtins.trace` output, never module warnings, so a
module deprecation is visible in the log and not in the records.

The fields consumed are `attr`, `attrPath`, `drvPath`, `outputs`, `name`,
`system`, `cacheStatus`, `neededBuilds`, `neededSubstitutes`, `warnings`,
`extraValue`, `error` and `fatal`. `isCached` is deprecated in favour of
`cacheStatus` and is ignored. Unknown fields are kept rather than
rejected, because records gain them between releases.

A success record with no `out` output is reported as an error for that
attribute. Every attribute of the select expression is a
`system.build.toplevel`, so such a record is malformed rather than a
configuration without an output, and there would be nothing to build,
sign or copy.

## 8.9 Failures

`nix-eval-jobs` exits 0 even when individual attributes fail: an
attribute set containing `broken = throw "nope"` gives one `error`
record and exit status 0. The decision therefore comes from the
records and not from the exit status.

A non-fatal error record becomes one `job-error` on the wire and one
build on the dummy builder (§9.3), carrying the attribute and the error
as properties, so that a failed attribute is visible as a failure rather
than as a missing result. The run continues. The errors also accumulate
in the evaluation step's own `eval-errors` log, so one place holds the
whole list while each attribute gets a row, and the step ends with
WARNINGS.

**A machine that the commit does not have is not an evaluation error.**
The caller names the machines (§8.2), and the orchestrator names those
of the table it read when it started (§9.3), so a commit that removes a
machine is evaluated with a list that still has it. `mkJob` throws for
that name (§8.3), and nix-eval-jobs writes a non-fatal error record as
for any other `throw`. The evaluator recognises the record by the last
line of its error, which is the message of the `throw`:

    error: clan-destiny-evaluator <token>: <machine> is not in nixosConfigurations

compared whole, with the attribute of the record as the machine
(`evaluate._absent_or_record`). It then sends a `job-error` with `absent`
set and a text of its own. The comparison is on the last line because
the trace above it quotes the source of the `throw`, for this error and
for an error on a line next to it.

The token is sixteen hexadecimal digits from `secrets.token_hex`, new
for each run. A module of the evaluated commit cannot read the
`--select` text, so it cannot throw the same message to make its own
failure read as an absence.

An absent machine counts in the error count of `evaluate-done`, has no
record in the store, and triggers nothing: neither a pipeline nor a
build on the dummy builder (§9.4). The evaluation step lists it in an
`absent` log and ends with WARNINGS.

`fatal: true` aborts the run after the record is emitted. The record is
still announced, so the error is readable, and a `failure` follows it so
that the stream ends: the record list is incomplete and the caller must
treat the whole run as failed. A `fatal` record triggers nothing on the
dummy builder, because a build per attribute would suggest that an
attribute is what went wrong when what went wrong is the run.
nix-eval-jobs makes a `StackOverflowError` fatal, in
`Evaluator::evaluate` (`src/worker.cc:347-352`), so one machine's stack
overflow ends the whole fleet's run, and the per-machine isolation of
check 33 does not cover it (§16.29).

A violation of the independence precondition of §9.2 ends the stream the
same way. The evaluator stops announcing records and closes with a
`failure` naming the pairs, because the order the caller already
triggered in means nothing and cannot be repaired after the fact.

Exit 1 from `nix-eval-jobs` means a usage error, a failure to evaluate
the root or the flake, a fatal record, a worker killed by a signal other
than `SIGKILL`, a worker exiting 1, or a closed standard output. The
evaluator reports any non-zero exit as a `failure` and the step fails;
when the watchdog of §8.3 is what ended the process, the `failure` says
so and gives the timeout. **The failure carries the end of standard
error.** The error that ended the run (a lock file that needs updating,
a syntax error in `flake.nix`, an input that cannot be fetched) is
written there and nowhere else, and the log is in a directory only the
evaluator can read, so the last whole lines of this run's section of it,
at most 1536 bytes (`evaluate.STDERR_TAIL_BYTES`), are the part a reader
of the build gets.

Every other error of a request is a `failure` too: a peer that is not
an accepted account, a request that cannot be read or decoded, a
reference that does not resolve, a source that cannot be fetched. The
client prints a `failure` on its standard error and exits non-zero; it
exits 0 only after `evaluate-done`.

Standard error is appended to one log per commit,
`/var/lib/clan-evaluator/logs/<commit>.log`, under a header per run that
gives the time, the reference and the commit, so a second evaluation of
a commit is read beside the first rather than over it. The full list of
each machine's vars problems and of the shared generator conflicts is
written to the same log. The logs are pruned with the records: a
commit's log is kept while its record is, and the newest `recordsKept`
of the others, by modification time, are kept too, because a run that
recorded nothing is the run whose log is wanted.

A stream that ends with neither `evaluate-done` nor a `failure` is an
error of its own, reported by the client. The evaluator being killed
mid-run would otherwise read as an evaluation that found however many
machines it had reached, which is the one wrong answer available here.

The evaluation step repeats the checks on its side and fails when: a
buildset could not be created; a line of the client does not decode, a
machine is reported twice, or a machine has no pipeline on this master;
a `fatal` record arrived; the command failed; no `evaluate-done`
arrived; or a requested machine has neither a record, nor an error, nor
an absence.

## 8.10 Serialisation and caching

A single master lock named `nix-eval` (`LOCK_EVAL`), held exclusively by
the evaluation step, keeps two evaluations from running against one
memory budget. It says what the topology already does: there is one
evaluation builder with one worker, and a builder runs one build per
worker at a time (§9.4), so a second push's evaluation waits for the
first whatever the lock does, and the evaluator serves one request at a
time besides (§8.4). The lock is kept for the arrangement it protects
against, a second worker added to the evaluation builder, which would
otherwise run two evaluations against the one evaluator and its one
budget. That is why it is a master lock and not a worker lock.

The lock covers the evaluation and nothing after it. A lock is held
for as long as the step that takes it runs: `BuildStep.startStep`
releases the step's locks after its `run` returns
(`buildbot/process/buildstep.py:626`). The evaluation build has no step
after the evaluation, because each machine's pipeline is triggered as
its record arrives and is not waited for (§9.4): the step waits only
until each buildset exists. The lock is therefore released the moment
the evaluator has answered, which is when its memory budget is free, and
a second push evaluates as soon as the first has finished evaluating.

**Nothing memoises the evaluation itself.** nix-eval-jobs opens the
evaluation cache only to force its root, `nixosConfigurations`, through
an `InstallableFlake` cursor, in `evaluateFlake` (`src/worker.cc:111-123`);
every machine below it is evaluated on raw values, so no machine's
result is cached and an unchanged tree is evaluated again in full. What
a second run of one commit saves is the fetch, which the git clones in
the cache directory answer, and the writing of `.drv` files already in
the store. It then reports `cacheStatus = local` for every machine, and
§9.1 makes each machine's build a validity query and a garbage
collection root. The deadlines of §8.3 are sized on the cold figure for
that reason.
