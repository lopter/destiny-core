<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 3. Topology

This section states which role does what, the path a closure takes from
a push to a running system, and where the trust boundaries are.

## 3.1 Roles

| Role | Host | What it runs |
|---|---|---|
| master host | the machine on which destiny-config enables `clan-destiny.ci.buildbot-master` | the buildbot master, PostgreSQL, the master-local worker (§5.2), and nginx for the web interface. It is also the git server host: gitolite, to which every reference is pushed and against which every reference is resolved (§14), and the gitolite hook, run there |
| build host | `wks-sfo-wintermute`, `buildHost` in clan-destiny, `library/nix/ci/ownership.nix` | the latent buildbot worker (§5.1), the evaluator and the vars gate it runs (§8, §11), every build, the sending end of every copy (§10), and `clan-signer-store`, the account through which the signer reaches the store and the records of this host (§7.7) |
| signer host | the machine that destiny-config names in `clan-destiny.ci.buildbot-master.signer.host` | the signer (§7): every signing policy key, and the forced command that sshd runs for the key of the build host. It runs no buildbot worker and no other service of this design |
| cache host | `nsrv-sfo-ashpool` for the zone `sfo`; `nsrv-cdg-jellicent` for the zones `cdg`, `cfr` and `cfr2` (§3.4) | the `nix-grpc-daemon` receiver of the copies, and harmonia, the zone cache (§10) |
| deploy target | every machine that the clan builds and that has a cache host (§3.4, §3.5) | the deploy agent of §12 |

The deploy agent is the only part of this design that is installed
fleet-wide. The build host is also a deploy target, so it runs the agent
as well. A cache host uses the same agent for the two requests of §12.7
and §12.11.

An assertion of `ci/buildbot-master.nix` refuses a signer host that is
the build host.

## 3.2 Evaluation fixes the worker placement

Nix cannot offload evaluation. A remote builder offloads realisation
only. `--eval-store` changes where `.drv` files are written, not where the
evaluator runs. nix-eval-jobs also forces `builders` to empty, so an
import-from-derivation cannot leave the local machine.

A cold evaluation of one machine closure measured about twelve minutes of
wall time on another machine of the clan, with the default `--workers 1`.
The master host is slower than that machine. The evaluation therefore
runs on the build host. That is why the evaluator is there (§8.1), why a
buildbot worker must run there, why the vars gate runs there as well
(§11.3), and why the closures and the records the signer checks them
against stay there.

The signer is not on the build host. It is on the signer host, where the
master drives no worker, so that the host on which a compromised master
has command execution holds no signing key (§7.7). The signer signs in
the build host's store over a connection that it opens itself. That is
how a signature is added to a closure that never leaves the builder.

When a worker runs on the build host, a remote builder driven from the
master host would add a store protocol to the hot path and a second
transfer of every output, for no gain. The worker therefore builds, and
the results are copied outward (§10).

## 3.3 Store and cache flow

This subsection states the order in which a push reaches a running
system, and which component does each step.

1. The master asks the evaluator to evaluate the reference being built,
   for every machine this clan builds (§8.1, §8.2). The `EvalJobs` step
   runs the client of the evaluator socket on the build host.
2. The evaluator resolves the reference to a commit itself. It evaluates
   that commit, writes what each machine evaluates to into a record
   store as it goes, and streams one record for each machine back, with
   the commit and the store path of the source it read (§8.6).
3. The master triggers one pipeline for each machine as the record of
   that machine arrives (§9.4). A machine does not wait for the rest of
   the fleet to evaluate, and the evaluation build does not wait for the
   pipelines.
4. The pipeline realises the outputs of the machine on the build host
   with `nix build`, and roots them there with an out-link. The step
   runs also when the outputs are already present (§9.1). Outputs stay
   local.
5. The pipeline asks the signer to sign the machine closure, over ssh
   from the build host to the signer host. The signer selects the signing
   policy from the reference, resolves the reference itself, reads the
   record of that commit from the build host, and signs only the path
   that the record names, with the key of that policy, in the build
   host's store (§7.4).
6. The pipeline copies the signed closure to the receiver of the zone of
   the machine, with `nix copy --to grpc://… --substitute-on-destination`
   (§10.1).
7. The pipeline adds the signatures of the build host to the copies of
   the receiver that carry none: the deploy agent of the build host
   sends the signatures of the closure over ssh, and the deploy agent of
   the receiver adds those that verify over its own copy (§12.11). The
   pipeline then asks the receiver's agent to register a garbage
   collection root (§10.5, §12.7), and removes the out-links of step 4.
8. harmonia on the receiver serves the closure to the machines of that
   zone (§10.4).
9. The pipeline triggers the deployment build of the machine, and does
   not wait for it. The deployment build runs on the master-local
   worker. When the target answers and the vars of the machine are
   present and current (§11), the deploy agent on the target realises
   the closure from the cache of its zone, proves where it came from,
   and activates it. One deployment of a machine runs at a time (§12).
10. When the deployment of the master host activates a new settings file
    for the master, the master completes its running builds, starts
    again on the new settings and tables, and evaluates the reference of
    the run again (§4.1.1, §9.6).

Cache status decides no step: the build of step 4 runs in each case,
because its out-link roots the closure on the build host until the copy
(§9.1). One other question decides steps 5, 6, 7 and the trigger of
step 9: whether the signing policy of the pushed reference covers that
machine. A machine that it does not cover is evaluated and built, and
the sign step then skips, with the steps that depend on a signature.
That is the scope of the policy and not a failure (§8.2, §9.4).

`nix-grpc-store` is a copy target here, not a remote builder. The batched
`QueryPathInfos` call and the server-driven `FetchNars` stream make a
closure copy bandwidth-bound instead of round-trip-bound. That is what
the link from the build host to a receiver in another zone needs.

## 3.4 Zones

This subsection states which receiver serves each machine this clan
builds.

Invariants: K-4 (§18).

| Zone | Receiver |
|---|---|
| sfo | `nsrv-sfo-ashpool` |
| cdg | `nsrv-cdg-jellicent` |
| cfr | `nsrv-cdg-jellicent` |
| cfr2 | `nsrv-cdg-jellicent` |

This table is `zoneReceivers` in clan-destiny,
`library/nix/ci/ownership.nix`. No host in `cfr` or `cfr2` has a cache,
so the two zones use the receiver of `cdg`.

The zone of a machine comes from its name, through `zoneFromHostname`,
which recognises the four zones above and returns null, with a warning,
for a hostname that carries none of them (destiny-core,
`library/nix/zoneFromHostname.nix`).

A name is therefore not sufficient. `zoneByMachine` gives the zone of a
machine whose name carries none, and has priority over the name:

| Machine | Zone | Why |
|---|---|---|
| `lady-3jane` | sfo | no zone in its hostname |
| `watson` | sfo | no zone in its hostname |

`zoneOf` reads `zoneByMachine` first, then `zoneFromHostname`.
`receiverOf` gives the receiver of the zone of a machine, or null.

The resolution is an error and not a fallback. A machine this clan
builds (§3.5) that resolves to no receiver is in
`diagnostics.machinesWithNoReceiver`, and
`nixosModules/ci/ownership-assertions.nix` fails the evaluation of every
machine with an assertion that names it. The alternative is a build that
succeeds and copies its result nowhere. `straylight` also resolves to
null and needs no entry: it is not built (§3.5). Only the machines that
are built are read, so that `zoneFromHostname` does not warn about the
others.

Both maps are constants of `library/nix/ci/ownership.nix` (§15.2). The
master module renders them into the ownership table, a JSON file with
one row for each zone and one row for each machine, and the master reads
that file when `initialize()` runs, because builders are static between
two reconfigurations (§9.3). The master refuses a table in which a
machine that is built names no zone, or names a zone that has no row
(destiny-core, `codebases/clan_destiny/tables.py`, `Ownership`).

`buildCacheOf` derives the name of each zone cache from the same maps
(§10.4). It throws for a zone that has no receiver.

## 3.5 What this clan builds

`buildableSystems` names the nix system doubles this clan builds, and it
is `[ "x86_64-linux" ]`. A machine is built when its `system` is in that
list. The `system` of a machine is a setting of its row in the
`ownership` clan service instance, in clan-destiny,
`library/nix/clan/flake-module.nix`.

Invariants: K-4 (§18).

`wks-sfo-wintermute` can produce more than that. It builds
`aarch64-linux` through `boot.binfmt`, and declares both doubles on its
`remote-builder` server role. The difference between what it can produce
and what `buildableSystems` names is one decision: emulated builds are
too slow to use, so `straylight` and `rpi-cdg-hass` are not built. An
assertion keeps `buildableSystems` within what the builder declares, so
the list cannot name a system that nothing here can produce.

`straylight-darwin` is `aarch64-darwin`, which no host in this topology
can produce.

`unbuiltMachines` records the omissions and excludes nothing: a machine
whose system is outside `buildableSystems` already gets no builders. It
holds `rpi-cdg-hass`, `straylight` and `straylight-darwin`. A machine
that is not built and that is not named there is reported by a warning,
so a machine added to the clan is not left unbuilt unnoticed. A name in
the list says that the omission is intended.

`deployableMachines` holds the machines that are built and that have a
receiver. Only those run the deploy agent and get signatures.

Both lists are constants of `library/nix/ci/ownership.nix`. The
assertion compares `buildableSystems` with `builderSystems`, which that
file reads from the `server` role of the `remote-builder` instances,
through the resolved inventory view of `library/nix/inventory.nix`
(§15.2). `nixosModules/ci/ownership-assertions.nix` reports the
assertion (`diagnostics.unproducibleSystems`) and the warning
(`diagnostics.unacknowledgedMachines`) (§15.2).

## 3.6 The trust boundaries

The master is the component most exposed to the network, and the one that
holds the most state. This design assumes that the master can be
compromised: the `buildbot-master` account and everything it can reach,
which includes command execution as `buildbot-worker` on the build host
(§16.3). The design bounds what that gives the attacker. Three
enforcement points stand between a push and a running system. The master
is none of them.

| Enforcement point | Enforces | Where the rule is | Invariants (§18) |
|---|---|---|---|
| gitolite | person → reference | the gitolite configuration, on the git server host | I-1 |
| the signer | reference → signing policy → signing key | the signer's own configuration on the signer host (§7.3) | I-2 to I-5 |
| the deploy agent | signing key → may activate on this machine | the target's own NixOS configuration (§12.4) | I-7 to I-10 |

The master chooses whether to ask for a signature, and which machine to
deploy. It does not choose the answer, and it does not choose the key:
the signer reads the policy out of the reference (§7.4 step 2), refuses a
reference that no policy covers or that two cover, and resolves that
reference itself instead of being told a commit. A target refuses a
closure that no key it accepts has signed (§12.4).

Each enforcement point, and the signer in particular, also believes
parties that are not enforcement points. A party in this table that is
compromised obtains what its fourth column says, whatever the
enforcement points check.

| Party | Believed by | For | Compromise yields | Recorded in |
|---|---|---|---|---|
| root on the git server host | gitolite | which commit a reference names | any reference moved, so `wip` and every shared machine; the master's account alone cannot write gitolite | §16.26 |
| the evaluator, `clan-evaluator` | the signer | "at commit C, machine M is path P" (§7.2) | `admin` signatures over a path it chooses; an escaped evaluation persists into later runs, those of the shared reference included | §16.6 |
| the build host's store: root there, its trusted nix users (the remote-builder account), a substituter it trusts, a build that escapes its sandbox | the signer | the hash, size and references of each path it signs (§7.4) | `admin` signatures over bytes of its choosing; root also holds the caller key and needs no push | §16.5, §16.6, §16.9 |
| root on the signer host | every target | that a signature came from the signer | every signing key | §16.9, §16.24 |

The master drives a worker on the build host, so a compromised master
has command execution as the user of that worker (§16.3), and two
consequences shape the design. The signing policy private keys are not
on that host; the builder holds a key whose forced command on the signer
host is the signer, which can ask for a signature and nothing else
(§7.6). The ssh key that can activate a system is not on that host
either; the builder holds a third key whose forced command can only
register a garbage collection root and add a signature that verifies
(§12.3).

The remote-builder clients hold the key of the trusted account, so they
are inside the signer's trusted base, and all of them are the
administrator's while the **shared hardware** condition holds (§1.1,
§16.5). An assertion of `ci/clan-signer-store.nix` limits the trusted
nix users of the build host to root, and to that account while every
client of the `remote-builder` instances that the build host serves is
a machine with no owner.

The signer host is outside the master's reach and is the second
enforcement point. It runs no worker, so a compromised master reaches it
only through the caller key and the checks of §7.4, and it reads the
record and the store over connections that it opens itself (§7.7).

What a compromised master can still do is listed in §16.1 to §16.4.
