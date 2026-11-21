<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 16. Accepted exposures

This section decides which exposures the design accepts. Every entry
opens with the same four rows (what is reached, the bound, why it is
accepted, and when to revisit), and the paragraphs after the table give
the mechanism. A condition named in a "Revisit" row is one of §1.1.

## 16.1 A compromised master can replay a closure

| Reaches | any machine, returned to an older closure the signer produced for it under a policy it accepts |
|---|---|
| Bound | the signature: only closures the signer genuinely produced for that machine (§7.5, §12.4); invariants I-2, I-4, I-7 (§18) |
| Accepted because | a nix signature carries no time, and the only age a closure could carry is one a commit author writes |
| Revisit | if a target ever needs freshness, which would need a value the signer vouches for and not the commit |

The master chooses which toplevel to send to a machine (§12.3). It
cannot have an arbitrary path signed (§7.5) and cannot forge a reference
(§7.4), so it chooses among closures the signer produced for that
machine, from any reference of a policy the machine accepts, and an
older one is among them.

What this adds to §16.2, a master that stops deploying, is that a replay
can move a machine back off a closure it had already activated: a
machine that has a fix can be returned to a state before it. The
per-machine deploy lock and the superseded check (§12.6) keep an honest
but slow queue from doing this; a compromised master skips both.

Garbage collection retention is not a second bound. Only the newest
`generationsKept` roots per machine survive on a receiver (§10.5), but a
compromised master can copy an old closure back from the build host
(§16.3) and pin it with the builder key (§16.4). The three enforcement
points of §3.6 are unaffected; what is given up is freshness.

## 16.2 A compromised master can refuse to deploy

| Reaches | every machine, left on whatever it runs |
|---|---|
| Bound | none in this design |
| Accepted because | nothing can make a deployment happen against the party that schedules it; a master that ignores the vars verdict, or asks for an evaluation of other machines, is the same case (§11.3) |
| Revisit | — |

The mitigation is visibility, not prevention: build and deploy status is
in the web interface and in each target's journal.

## 16.3 A compromised master has unprivileged command execution on the builder

| Reaches | arbitrary commands as `buildbot-worker` on the build host, `wks-sfo-wintermute` |
|---|---|
| Bound | that account on that host. The only other worker runs inside the master process (§5), and the deploy agent grants no shell (§12.3); invariants I-6, I-11, I-12 (§18) |
| Accepted because | a buildbot worker runs what its master tells it to, by design, and one build host is the cost of evaluating there (§3.2) |
| Revisit | — |

What `buildbot-worker` holds for the signer is a key whose forced
command is the signer, which may ask for a signature and nothing else
(§7.6). That is why the signer is not on this host and runs no worker
where it is (§7.7).

## 16.4 The builder can pin a garbage collection root on a receiver

| Reaches | up to `generationsKept` roots (three by default) per machine of the receiver's zone |
|---|---|
| Bound | the agent verifies the closure against the rooted machine's own keys before pinning (§12.7), and prunes as root; the key cannot activate anything; invariants I-10 (§18) |
| Accepted because | a slot filled by a closure of a policy that machine activates from is a slot that machine could have been deployed with; the cost is disk and retention, not authority |
| Revisit | — |

`buildbot-worker` holds the key whose forced command on each receiver is
`serve --allow ping --allow register-root --allow add-signatures`
(§12.3; `authorizedKeyLine` in
`library/nix/nixosModules/ci/deploy-agent.nix`), and by §16.3 a
compromised master holds it too. The other roots it can reach on a
receiver are temporary: through the gRPC identity, a `write` caller that
names a session in `x-nix-session` holds the paths of its calls until an
hour after the session's last call (§10.5), and the daemon drops them
when it exits. Those roots pin disk and nothing else.

Three pins of other closures push out the root of the closure a machine
runs, and the zone cache loses it at the next collection that has to
free space (§10.5). The machine keeps its own copy, so what is lost is a
later realise of that closure from the cache. The two powers are on two
keys for this reason (§12.3).

## 16.5 A trusted nix user is bounded by the policy signature on a target, and by nothing on the build host

| Reaches | on the build host: `admin` signatures over bytes of the user's choosing, for every shared machine |
|---|---|
| Bound | on a target, step 4 of §12.4; on the build host, only the assertion that every trusted user is the administrator's (§7.7); invariants I-7, I-18 (§18) |
| Accepted because | every remote-builder client is the administrator's machine |
| Revisit | **shared hardware** ends, or a remote-builder client gains an owner |

A trusted nix user can place arbitrary bytes at an input-addressed path
of their choosing, with any name and `ultimate = true`, through
`--no-check-sigs`, in nix's `performOp`, `case
WorkerProto::Op::AddToStoreNar` (`src/libstore/daemon.cc:966-981`). On a target, steps
2 and 3 of §12.4 do nothing against that and step 4 holds, because no
store access produces a signature over a key the user does not have. On
the build host the signer turns store contents into a policy signature
(§16.6), so the next signature of that path vouches for the user's
bytes.

The remote-builder service makes its builder account, `nix-builder`, a
trusted user on the **server** of each instance
(`library/nix/clanServices/remote-builder/default.nix`, `userName`,
under `roles.server`). The inventory
(`library/nix/clan/flake-module.nix`, instance
`remote-builders-wintermute`) gives that role to `wks-sfo-wintermute`,
so the clients that hold that account's keys (`lady-3jane`, `straylight`
and `straylight-darwin`) are trusted users of the store the signer signs
in. `library/nix/nixosModules/ci/clan-signer-store.nix` asserts
(`untrustworthy == [ ]`) that every trusted user of the build host's
daemon other than root is the remote-builder account, and that every
client of that account is admin-class, which means that its ownership
row has no owner (`isAdminClass`, §7.7). A group entry such as `@wheel`
fails the assertion too.

## 16.6 The signer believes the evaluator, and the build host's store

| Reaches | `admin` signatures, for every shared machine, over a path a falsified record names or bytes a falsified store holds |
|---|---|
| Bound | the evaluator holds no key, so a signature still takes a request; the facts are checkable by evaluating the commit again; invariants I-3, I-5 (§18) |
| Accepted because | re-deriving "at commit C, machine M is path P" in the signer is an evaluation, and evaluating where a key is readable puts the key one `open()` from the pushed code (§7.2, §8.1) |
| Revisit | **single pusher** ends: the per-run evaluator sandbox comes first. **shared hardware** ends, for the store |

The signer establishes the reference and the commit itself (§7.4) and
takes the rest from the evaluator's record (§8.6). The evaluator is
reachable only from `buildbot-worker`, behind a directory mode, a socket
group and a peer check, and the signer reads its record over a
connection it opens itself (§7.5). None of that narrows what a falsified
record reaches.

**The store.** The signer also believes the build host's store for the
hash, size and references of every path it signs (§7.4). Nothing checks
those against the derivation: an input-addressed path is named after its
derivation, not its content. The daemon computes the values itself for
what an untrusted client adds, so no account the master reaches can make
the store lie. Four parties can:

- root on the build host;
- every trusted user of its daemon, which is each remote-builder client
  (§16.5);
- whoever controls a substituter the build host uses, with a key in its
  `trusted-public-keys`;
- a build that escapes the sandbox.

Each can place bytes their derivation did not produce at a path an
evaluation records. The signer signs it, and a target's
`nix store verify` accepts it, because the hash really is the
content's (§16.9).

**An evaluation that escapes persists across runs.** Every reference is
evaluated by one uid, `clan-evaluator`, in one resident service, and the
vars gate's metadata is evaluated inside the same nix-eval-jobs jobs
(§11.3). A nix evaluator bug that escapes gives the pusher that uid, and
what the uid writes survives into later evaluations, the next one of
`wip` included:

| Place | Why it persists |
|---|---|
| `/var/cache/clan-evaluator` (`XDG_CACHE_HOME`) | nix's git clones under `nix/gitv3/` are updated with `git -C <clone> fetch`, in nix's `GitRepoImpl::fetch` (`src/libfetchers/git-utils.cc:735-751`), so a clone's own `config` and `hooks/` apply to a later fetch; the fetcher cache, `fetcher-cache-v4.sqlite` in `CacheImpl::CacheImpl` (`src/libfetchers/cache.cc:49`), and the evaluation cache, `eval-cache-v6` in `AttrDb::AttrDb` (`src/libexpr/eval-cache.cc:78`), are read by later runs |
| the record store, `/var/lib/clan-evaluations` | any commit's record, not only the one being evaluated |
| the state directory, `/var/lib/clan-evaluator` | the evaluation logs and the per-commit garbage collection roots |
| a process that leaves the process group with `setsid` | the watchdog kills the group, and such a process stays in the unit's cgroup until the unit stops |

Through any of these, a later evaluation of `wip` reports a path the
attacker chose; the master builds it and the signer signs it with the
`admin` key, and neither has to be compromised. The signer's binding of
a reference to a key does not narrow it.

The hardening of §8.1 is what is done instead of a sandbox: nothing nix
or git reads as configuration is writable by the uid
(`library/nix/nixosModules/ci/clan-evaluator.nix`, the unit's
`Environment`, and `library/nix/nixosModules/ci/git-credential.nix`,
`environment`).
`NIX_USER_CONF_FILES=/dev/null` leaves no per-user `nix.conf` and no
`plugin-files`, read in nix's `nixUserConfFiles`
(`src/libstore/globals.cc:163-181`); `GIT_CONFIG_GLOBAL=/dev/null` and
`GIT_CONFIG_NOSYSTEM=1` leave git none; `XDG_CONFIG_HOME`,
`XDG_DATA_HOME` and `XDG_STATE_HOME` are an empty read-only store path,
where nix reads the user registry, in `getUserRegistryPath`
(`src/libfetchers/registry.cc:109`), and `trusted-settings.json`, in
`trustedListPath` (`src/libflake/config.cc:34`); the account has no
home, so `HOME` is `/var/empty`. A foothold that outlives the escape is
therefore one of the places in the table. Because the gate evaluates
there too, `buildbot-worker` evaluates no pushed code.

A compromised evaluator, or anyone who can write its record store, makes
the signer sign any store path for any machine of the policy a request
names. It does not need to send the request: the master chooses the
reference, and an honest master forwards the path the evaluator
reported. The evaluator is not the account §16.3 hands a compromised
master, so this is a separate compromise.

**Single pusher.** While only the administrator can push a branch the
evaluator evaluates, an escape is the administrator's own code. Before a
machine owner is granted push access, this entry is revisited (§20.3).
The change it is revisited for is a per-run sandbox: a fresh uid, home
and cgroup per evaluation, with records written only by a parent the
evaluation cannot reach.

## 16.7 One read-only git credential serves every continuous integration service

| Reaches | read access to clan-destiny, destiny-core and destiny-config, from a compromise of the evaluator or the signer account |
|---|---|
| Bound | the key carries no write grant (§14.2) |
| Accepted because | those repositories are already readable by every machine in `@clan-destiny-machines` and by every owner (§16.15), so a key per service would be the same capability held twice, and one more rotation |
| Revisit | — |

The evaluator on the build host and the signer on the signer's host
read the same key, the generator `clan-destiny-ci-git-key` (§8.5). The
separation that matters is the signing key, which is not on the build
host (§16.9).

## 16.8 A reference that moves under a build costs that build

| Reaches | the sign step of every machine whose path the new commit changes |
|---|---|
| Bound | availability only: nothing wrong is signed, and the push that moved the reference signs on its own run; invariants I-3, I-4 (§18) |
| Accepted because | the alternative is a commit in the request, which would let a compromised master point a fresh signature at any recorded evaluation (§7.4) |
| Revisit | — |

The evaluator and the signer resolve the same reference minutes apart
(§7.5). When a push lands in between, the signer looks up the record of
the new commit, and refuses unless that record already names the same
path for the machine.

## 16.9 One uid on the signer's host holds the whole signing roster

| Reaches | every signing key, from root on the signer's host; `admin` signatures, not keys, from control of the build host's store; every key, from a defect in the signer |
|---|---|
| Bound | the keys are on a host the master drives no worker on; a build-host compromise yields signatures only while it lasts, each one in the signer's journal (§7.6); the key file comes from the selected row only (§7.4 step 2); invariants I-2, I-6 (§18) |
| Accepted because | one signer for `admin` plus a handful of owners costs less than a uid and a host account per policy, and moving the keys off the build host defends against their theft (§7.6, §7.7) |
| Revisit | **shared hardware** ends; or policies become numerous, or someone other than the administrator can add one (§7.6) |

**Root on the signer's host holds the roster.** Placing the keys there
defends against their theft by a compromised master, a compromised build
host or a build that escaped its sandbox. It does not defend against
their use, and not against root on that host (§16.24).

**Control of the build host's store gets `admin` signatures.** The
signer believes the build host for the evaluator's record and for the
hash, size and references of each path (§7.2). Root there controls both
and needs no push: it holds the caller key, sends
`ref = refs/heads/wip`, and the signer resolves `wip`'s real tip, reads
that commit's record, which root rewrote, and signs the path it names.
The other three parties of §16.6 control the store only; they fill the
path the next evaluation of the shared branch records, and the pipeline
asks for the signature for them. Nothing on the build host can read a
key, so cleaning it ends the exposure without a rotation.

**A defect in the signer reaches every key.** One process holds the
roster. The obligation that leaves is narrow: the key file passed to
`nix store sign` comes from the row the reference selected and nothing
else, kept in one function (`clan_destiny.buildbot.signer.sign.sign`,
§13.6) and exercised by checks 8, 58 and 59 of §17. A second signer for
one policy changes no part of §7.4 (§7.7).

## 16.10 A revoked policy key is honoured until every machine has activated its revocation

| Reaches | closures already signed with the revoked key, on machines that have not activated the revocation |
|---|---|
| Bound | the signer stops signing with it when its host activates the change, and that host is deployed first; using the window also needs the master's deploy trigger or the deploy key; invariants K-3 (§18) |
| Accepted because | a machine's accepted keys come from its own configuration, so a revocation reaches it only with a deployment |
| Revisit | — |

Revocation marks a key version `revoked` (§7.10). A compromised `admin`
key is replaced with `clan machines update` rather than through the
pipeline (§20.8). Paths that verify only under the revoked key stay in
the zone caches until the purge of §12.10 removes them.

## 16.11 A machine that fails its gate is still built

| Reaches | a build, and no deployment, of a machine whose vars are stale |
|---|---|
| Bound | the deployment is skipped (§11.6); invariants I-19 (§18) |
| Accepted because | a build proves the code is sound and a gate failure is about secrets; building anyway keeps a secrets problem from hiding a compilation problem |
| Revisit | — |

## 16.12 A redundant build after a substituter outage

| Reaches | build time |
|---|---|
| Bound | an unreachable substituter is treated as a miss, so the build step builds what it would have fetched, and never produces a wrong closure (§9.1); invariants L-1, L-4 (§18) |
| Accepted because | the error is in the safe direction |
| Revisit | — |

## 16.13 A copy to a receiver is bounded only by its step's deadline

| Reaches | the build host held awake, and one machine's pipeline held, for up to the copy's `maxTime` |
|---|---|
| Bound | `clan-destiny.ci.buildbot-master.deploy.copyMaxTimeSec`, eight hours by default (§10.2); invariants L-1, L-4 (§18) |
| Accepted because | `nix copy --substitute-on-destination` substitutes inside the `QueryValidPaths` call and prints nothing on the sending side while the receiver downloads, so a silence timeout would end a healthy first copy |
| Revisit | — |

The copy step therefore has no silence timeout. The gRPC client sets no
deadline, so `maxTime` is what ends a copy to a receiver that stays
connected; one that vanished mid-call is noticed by the client's
keepalive, and the call fails once the client's retries run out (§10.1).
What the receiver already substituted stays valid, so a later run
resumes. The copy holds the build host's sleep lock throughout, which is
intended.

## 16.14 The build host can suspend between two sleep locks

| Reaches | one build, ended in RETRY and run again from its first step |
|---|---|
| Bound | the gap between one step's command and the next, after the wake grace of the suspend policy (§6.1, rule 2); the worker unit stops on the way into suspend, so the master sees the disconnect (§5.1, §6.4); invariants L-1, L-4 (§18) |
| Accepted because | re-signing is harmless and the copy is idempotent, so it costs time only, and a lock spanning a whole build would need a process that outlives the step that started it |
| Revisit | — |

Every shell step on the build host holds a logind block inhibitor for
the length of its command (§6.4). The policy that suspends the build
host is outside this specification (§6.1), and with a build host that
never suspends this exposure does not exist. With a policy that honours
the contract of §6.1, two windows are left:

| Window | What covers it |
|---|---|
| between the wake and the first lock | the wake grace that rule 2 of §6.1 requires from the suspend policy, which is not part of this specification: 600 seconds or more, two times the substantiation deadline of the master (`WOL_START_TIMEOUT_SEC`, 300 seconds, in `clan_destiny.buildbot.master.constants.workers`). The master sends the magic packet again every 10 seconds until the worker attaches, within that deadline (§5.1, §6.5); a machine that never attaches suspends again by the policy, and the next build wakes it |
| between two commands | nothing: milliseconds, plus the master's own work inside a step, against whatever interval the suspend policy checks at |

A host that stops answering without the unit stopping, after a crash or
a pulled cable, is caught when the next build starts, by the master's
ten-second liveness check (`WOL_LIVENESS_TIMEOUT_SEC`, §5.1).

## 16.15 A machine owner reads the private branch

| Reaches | the sops recipient sets and the user and group tables, for every machine owner |
|---|---|
| Bound | read access to `clan-destiny` and `destiny-config` only (§14.2); invariants I-7, I-8 (§18) |
| Accepted because | this is the clan's own continuous integration, the machines in `@clan-destiny-machines` already have the same read access, and the `main` branch is the boundary for what leaves the clan |
| Revisit | — |

An owner bases their branch on `wip`, which is why the read grant is
needed.

## 16.16 A machine owner's derivations run on the builder

| Reaches | processor, memory and disk on the build host, and outputs in the store the signer believes |
|---|---|
| Bound | builds are sandboxed and evaluation is hardened (§8.1); no owner path is accepted as another machine's toplevel (§12.4 steps 2 to 5); invariants I-7, I-8 (§18) |
| Accepted because | building what an owner pushed is the purpose of the pipeline |
| Revisit | **single pusher** ends, together with §16.6 |

A push by an owner, or a forced evaluation of their branch (§4.5.1),
evaluates and builds their code on the build host. §16.6 records what
follows when an evaluation escapes, and §16.9 what follows from the
store. Disk and processor consumption are not bounded by this design.

## 16.17 A machine owner is root on their own machine

| Reaches | anything on the owner's own machine |
|---|---|
| Bound | the deploy agent's policy constrains what the master installs there, and keeps the owner's closures off shared machines (§12.4); invariants I-7, I-8 (§18) |
| Accepted because | ownership is what it means (§15.2) |
| Revisit | — |

## 16.18 Anyone who can push `wip` owns the fleet

| Reaches | every shared machine |
|---|---|
| Bound | gitolite's grants (§14.2); invariants I-1 (§18) |
| Accepted because | `wip` maps to the `admin` policy, every shared machine accepts it, and the signer signs whatever is at that reference's tip: gitolite is the trust root, and no part of §7 or §12 changes that |
| Revisit | **hand-kept grants** ends |

It is stated so that nobody mistakes the deploy path for a control on
administrators. gitolite runs on the master's host (§16.26).

## 16.19 The web session is a bearer token for an hour

| Reaches | the web interface, as the token's user, for up to one hour after capture |
|---|---|
| Bound | `cookie_expiration_time` of one hour (`COOKIE_EXPIRATION` in `clan_destiny.buildbot.master.constants.globals`); the cookie is `Secure`, `HttpOnly` and `SameSite=Strict`, and a websocket from another origin is refused (§4.3.4, §4.4.6); invariants I-15, I-16 (§18) |
| Accepted because | buildbot's session is the signed JWT itself, with no server-side store to revoke from |
| Revisit | — |

Three consequences follow:

- the token carries the groups the index read, so a user removed from
  `buildbot-admin` keeps the role until it expires, and a websocket
  opened before then stays open after it, because the token is checked
  only at the handshake;
- logout clears the cookie, but the browser keeps the Basic credential
  it cached and signs in again without a prompt, so ending a session
  means closing the browser;
- a page left open for more than an hour sends an expired token, and its
  requests are anonymous and refused until it is reloaded.

## 16.20 The identity assertion rests on the socket's directory

| Reaches | any identity in the web interface, for any process that can open `/run/buildbot-master/www.sock` |
|---|---|
| Bound | the directory at mode 0750, with `nginx` the only member of the owning group besides the master (§4.1); §17 verifies it; invariants I-15, I-16 (§18) |
| Accepted because | buildbot's `RemoteUserAuth` checks the header against a regular expression and nothing else (§4.4.4), and the socket is the only way in |
| Revisit | — |

The unsigned path also depends on `proxy_set_header` being present in
**every** location that proxies to buildbot: a location that declares
any `proxy_set_header` of its own inherits none from the server, and
every location here declares several, so a server-level directive is
silently ineffective (§4.4.4). Each location therefore takes the whole
list from `proxyHeaders`
(`library/nix/nixosModules/ci/buildbot-master.nix`). The same
per-location list clears `Authorization`, so the password nginx checked
does not reach the master. As a second guard, the virtual host answers
400 to a request that carries the identity header. §17 verifies the
directory mode, the header and the cleared `Authorization`.

## 16.21 Read access inside the web interface is not scoped

| Reaches | every build and every log of every machine, for every authenticated clan user |
|---|---|
| Bound | authentication (§4.4); invariants I-15, I-16 (§18) |
| Accepted because | buildbot's read-side matchers implement no `match_*` method and match nothing (`buildbot/www/authz/endpointmatchers.py:238-255`), so scoping would mean writing a matcher; logs naming a machine's services and paths are acceptable between clan users |
| Revisit | — |

## 16.22 A deploy key is not bound to the host that holds it

| Reaches | the agent of every machine, from any host that can reach it and holds one of the two keys |
|---|---|
| Bound | the forced command: the master's key admits `ping` and `deploy` on every machine, receivers included, and the builder's key `ping`, `register-root` and `add-signatures` on the receivers; a closure must carry a signature from a policy the machine accepts (§12.3, §12.4), and a receiver adds only a signature that verifies with an integrity key (§12.11); invariants I-7, I-11, I-20 (§18) |
| Accepted because | §3.6 assumes the master is compromised, and a compromised master is already at any permitted address; a copied key buys the replay of §16.1 from elsewhere, and the timing of a legitimate activation |
| Revisit | — |

The key lines carry no `from=`. Nothing bounds the age of what a key
holder activates, for the reason §16.1 gives. The per-machine deploy
lock and the superseded check (§12.6) keep an honest master from landing
an older closure after a newer one; they live in the master, and bound
nothing a key holder sends.

## 16.23 A missing policy key var fails every deployable machine's evaluation

| Reaches | the evaluation of every deployable machine, `nix flake check` and check 1 |
|---|---|
| Bound | the window between editing the table and committing the generated var, on the operator's own working tree (§15.10); invariants K-7 (§18) |
| Accepted because | degrading to an empty key list fails closed silently, at activation; a `throw` fails loudly at evaluation, as §7.8 does for the signer |
| Revisit | — |

The public half of a signing policy key is read at evaluation time
(`publicKeyOf` in `library/nix/ci/ownership.nix`). Only the policies
that reach a deployable machine have keys (`signedPolicies`), and only
the deployable machines read them (`deployableMachines`: buildable, with
a zone cache, running the deploy agent). Each trusts the integrity set,
the `live` and `retired` versions of every signed policy, in
`nix.settings.trusted-public-keys` and in the agent's step 5; its
accepted-key table carries the `live` versions of the policies covering
it (§12.4); each receiver trusts the integrity set for the copy (§10.1).
A `revoked` version is read nowhere (§15.2). `straylight`,
`rpi-cdg-hass` and `straylight-darwin` are not built
(`unbuiltMachines`), run no agent and are unaffected.

Two operations reach this state: adding a signing policy, and adding a
key version as `live` (§7.9). `clan vars generate` itself evaluates only
`config.clan.core.vars.generators.*` and `.finalScript` (clan-core,
`clan_lib/nix_selectors.py:191-199`, `:277`), and no generator of §15.8
reads a public half, so the command that produces the key does not need
it. Check 33's guarantee, that an evaluation error fails one machine
only, does not cover this class.

An untracked file reads like a missing one, because
`clan.core.settings.directory` is the flake's store copy (clan-core,
`modules/clan/top-level-interface.nix:116`), which for a git flake holds
tracked files only. The `throw` says so.

## 16.24 The roster is as safe as the signer's host

| Reaches | every signing key, from root on the signer's host by way of any service it runs |
|---|---|
| Bound | the design adds an account, one `authorized_keys` line and the key files, and nothing that listens or runs between two requests (§7.6); four assertions on the host (§7.7); invariants I-6 (§18) |
| Accepted because | it is strictly narrower than keeping the keys on the build host, which runs owners' derivations, is driven by a master assumed compromised, and is a workstation |
| Revisit | **shared hardware** ends |

The signer's host is not dedicated to the signer: it runs other
services, and each of them is a way to root on it. The four assertions
(`library/nix/nixosModules/ci/clan-signer.nix`) are: it is not the build
host and runs no buildbot worker; it runs no buildbot master; it runs no
evaluator; and it accepts the `admin` policy alone, because whoever can
have a closure activated there holds the roster.

A host that ran only the signer would close this exposure with no change
to §7. Two settings place the signer: which host enables
`clan-destiny.ci.clan-signer`, and
`clan-destiny.ci.buildbot-master.signer.host`, the only value that names
that host (§15.16).

## 16.25 A signer that cannot be reached stops every signature

| Reaches | every copy and deployment, while the signer's host is down or unreachable |
|---|---|
| Bound | builds still complete, and a rebuild of the evaluation once the host is back finds the closures in the build host's store, builds nothing, and signs them (§9.1); invariants L-11 (§18) |
| Accepted because | the signer's host is on the path of every signature by design (§7.7), and the failure is loud: ssh's own error, in the sign step's log |
| Revisit | — |

## 16.26 gitolite runs on the master's host

| Reaches | from root on the master's host: any reference moved, so `wip` and every shared machine (§16.18) |
|---|---|
| Bound | an account: the master's account cannot write gitolite's repositories or configuration, so a compromised master cannot move a reference; invariants I-1 (§18) |
| Accepted because | the git server serves more than this design, and the alternative is a host of its own for it |
| Revisit | **hand-kept grants** ends, or the master's host gains a service an owner controls |

The first enforcement point is the gitolite instance on the master's
host, which also runs the master's database and the web interface. For
the shared policy, root on that host is therefore equivalent to root on
the signer's host, without touching it. The post-receive hook that
reaches the master's change source runs on the same host (§14.1;
`library/nix/nixosModules/ci/gitolite-hook.nix` asserts that gitolite is
enabled where the hook is), and its password is the only credential of
this design that gitolite's account holds: gitolite's account reads it
through the `buildbot-change-source` group.

**Pushing to `wip` stays sufficient.** The signer does not verify a
signature on the commit it resolves. Verifying one would bound root on
this host to commits the administrator signed and no further: it could
still move `wip` back to any older signed commit, the replay of §16.1
without the master, and every commit an owner's work brings into `wip`
would need the administrator's signature. It would also add an
allowed-signers list, a second roster to rotate. While root on this host
is the administrator's own, that buys too little.

## 16.27 The pipeline deploys the hosts it runs on

| Reaches | the pipeline itself, through a deployment of the master's host, the build host, the signer's host or a receiver |
|---|---|
| Bound | a deployment of the master's host drains the master before it starts it again (§4.1.1), the switch survives its ssh session (§12.5), and every step of a pipeline is safe to repeat; invariants L-6, L-7, L-14 (§18) |
| Accepted because | these hosts are machines of the clan, and a separate path for them would be a second deployment system |
| Revisit | a staged rollout, which deploys a canary before the rest |

| Host | What its deployment does to the pipeline |
|---|---|
| the master's host | the switch reloads `buildbot-master.service`: the master starts no new build, completes the running builds, the deployment of its own host included, and exits. systemd starts it again with the new code, settings and tables, and the master evaluates again the run that changed it (§4.1.1, §9.6). New builds wait for the drain (§16.37). A switch that restarts PostgreSQL stops the master at once instead (§16.38) |
| the build host | `buildbot-worker` and `clan-evaluator` restart when their units change; the builds on the worker end in RETRY and run again, an evaluation in flight fails its run, and a later push or a forced evaluation brings the run back |
| a receiver | a restart of `nix-grpc-daemon` cancels the calls in flight to it, and the client retries each for `restart-grace` from the failure (§10.1), so a copy fails only when the daemon is not back within that window or an upload past the first 4 GiB of one call has to be replayed; a restart of harmonia fails the downloads in flight from it. Those machines stop at their copy or realise step until the next run |
| the signer's host | only requests that arrive while sshd restarts, since the signer keeps no state |

A deployment that breaks one of these hosts can break the path that
would repair it: a build host that no longer attaches, a signer that
refuses every request, or a master that does not start. The
administrator then deploys the host by hand (§20.1).

The master starts again with no person present, at the end of a drain
that can last hours. A master that does not start stops the pipeline,
and nothing reports it: the web interface does not answer, and that is
the signal. systemd tries 5 starts in 300 seconds, then leaves the unit
failed until an administrator acts (§20.4).

**Vars are the sharpest case.** Four ssh keypairs join these hosts
(§12.8): the deploy key, the builder key, the signer caller key and the
signer store key, each private half on one host and each public half on
others. A commit that regenerates one of them and reaches `wip` before
the administrator has delivered it to every holder (§1) is deployed in
whatever order its machines finish. The first activation can cut the
pipeline off from the hosts that have not yet received theirs: no
signature, so no deployment of the signer's host or the build host; or a
deploy key that targets refuse, which the probe reports as a refusal
(§12.6). The vars gate does not catch it, because a regenerated var is
current. Delivering first and pushing second prevents it (§20.6), and an
offline machine receives a new deploy key only when the administrator
reaches it.

## 16.28 A clan password can be guessed outside the web interface, and an administrator can be locked out of it

| Reaches | a clan user's password, guessed through another password service of the clan; and an administrator locked out of the web interface for fifteen minutes |
|---|---|
| Bound | for the guessing, five failed attempts per fifteen minutes, per account and per host, and no bound across hosts; for the lockout, the same five attempts, each in nginx's access log; invariants I-15, I-16 (§18) |
| Accepted because | the guessing path belongs to the other services; the lockout needs someone who knows the login and can reach a password service of the master's host, and the administrator keeps every other way into the fleet |
| Revisit | when a password service that is published outside the tailnet has no rate limit of its own, or the clan stops using one password per user |

The web interface bounds guessing with a per-address rate limit
(`limit_req`, `loginRate`) and a per-account lockout (§4.4.3). A clan
user's password is the same on every machine
(`library/nix/nixosModules/usergroups.nix`, the generator
`clan-destiny-user-passwords`). Every network service that checks it
goes through `clan-destiny.pam.passwordServices`
(`library/nix/nixosModules/pam.nix`): `pam_faillock` with `deny = 5` and
`unlockTimeSec = 900`, then `pam_unix`. The syncthing module
(`library/nix/nixosModules/syncthing.nix`) declares one such service per
user, and each accepts that user only.

Two properties of that stack make the exposure:

- the services of one host share one tally, the directory
  `/run/clan-destiny-faillock`, and each host has its own. An attacker
  therefore gets five guesses per fifteen minutes on each host that runs
  a password service, and the rate limit of the web interface does not
  apply to the other services. A service that is published outside the
  tailnet gives those guesses to the internet;
- the lockout is per account and not per caller, and a failure on any
  password service of the master's host counts against the web
  interface. Anyone who can reach one of them and knows an
  administrator's login can lock that login out of the web interface. A
  login that fails the group check of the `nginx-buildbot` service
  records no failure, because the check is `requisite` and runs before
  `pam_unix`.

## 16.29 A stack overflow in one machine aborts the whole fleet's evaluation

| Reaches | every machine not yet announced in that run |
|---|---|
| Bound | one run: the machines already announced keep their records and pipelines, and the evaluation step fails naming the run as aborted (§8.9); invariants L-9 (§18) |
| Accepted because | it is nix-eval-jobs' own behaviour, and a run that fails whole is better than a short fleet reported as complete |
| Revisit | — |

nix-eval-jobs reports a stack overflow as a fatal error, in
`Evaluator::evaluate` (`src/worker.cc:347-352`), and throws on a fatal
record, in `Scheduler::onResponse` (`src/nix-eval-jobs.cc:464-467`). A
worker that dies on a signal other than `SIGKILL` ends the run the same
way, through `throwExited` in `Scheduler::onEof`
(`src/nix-eval-jobs.cc:474-488`). Check 33's guarantee does not cover
this class, the second after §16.23.

## 16.30 An edit to a generator's script goes undetected

| Reaches | a machine deployed with vars that its edited generator would produce differently |
|---|---|
| Bound | the convention of §11.7: a script-driven generator whose output depends on its script carries `validation.version = <n>`, bumped by hand with the script. No generator that clan-destiny defines sets `validation`, so for those the bound is the review of the change; invariants I-19 (§18) |
| Accepted because | hashing the script would change the hash on every nixpkgs bump of its `runtimeInputs`, and regenerate keys for nothing |
| Revisit | — |

The validation hash covers only what the generator's `validation` names,
in clan-core's `validationHash`
(`modules/clan/export-modules/generic-generator.nix:118-130`). A script whose
interpolated inputs are unchanged and whose body changed (`-t ed25519`
to `-t rsa`, a new file format) leaves the old files in place, and the
gate reports them current. A generator with no `validation` has a null
hash, which is never stale (§11.7), so the gate also does not see a
change to a Nix-level input that its script interpolates: `postfix-relay`
is the generator of clan-destiny in that case.

## 16.31 One leaked policy key vouches for bytes fleet-wide

| Reaches | forged bytes of a dependency path, in any deployable machine's closure |
|---|---|
| Bound | not a toplevel: step 4 of §12.4 checks the machine's own `live` keys; the attacker also needs to place the path in a store the machine substitutes from; a `revoked` key leaves the integrity set (§7.10); invariants I-7 (§18) |
| Accepted because | every private key lives under one uid on the signer's host (§16.9), so a key that leaks alone, without the roster, is mostly theoretical |
| Revisit | — |

The integrity set of step 5 is fleet-wide: `integrityTrustedPublicKeys`
in `library/nix/ci/ownership.nix`, every `live` and `retired` key of
every signed policy, plus `cache.nixos.org-1`, in the agent's
`integrityKeys` and in `nix.settings.trusted-public-keys` on every
deployable machine (§12.4). That is what lets a shared path, copied to a
receiver first by one policy's pipeline, pass the closure check of a
machine that accepts another. The check,
`clan_destiny.deploy_agent.provenance.check_closure_integrity`, runs
`nix store verify --recursive --sigs-needed 1` against that set, and nix
counts a signature valid when any trusted key verifies it, in the
`doSigs` lambda of `CmdVerify::run` (`src/nix/verify.cc:130-137`). The
toplevel stays bound by
`clan_destiny.deploy_agent.provenance.check_policy_signature` (step 4).
Placing the forged path takes something like the build host's gRPC
client certificate, or a trusted user on a receiver.

## 16.32 The master runs older code than its peers until its drain ends

| Reaches | evaluation, signing or deployment, stopped for as long as the master and a peer disagree on a protocol |
|---|---|
| Bound | the master starts again on the new code at the end of the drain that a deployment of its host starts (§4.1.1); readers ignore unknown fields, and a new field has a default for one revision; what is left is a change that removes, requires or reinterprets a field, or adds one to a request; invariants K-6, L-14 (§18) |
| Accepted because | the master completes its running builds before it starts again, so that a deployment of its own host does not stop them (§4.1.1, §16.27) |
| Revisit | — |

The pipeline deploys the build host, the signer's host and every
target, and their services pick up new code when the switch restarts
them. The master picks up new code when the deployment of its own host
has drained it. Until then it runs the older code: for the length of
the drain, which can be hours (§16.37), and while no run deploys the
master's host, for example when the signing policy of the pushed
reference does not cover that host, or when its pipeline stops before
the deployment.
Responses and records ignore a field their reader does not know, and a
field a revision adds has a default for the next one: `JobRecord.vars`
defaults to `VARS_ABSENT`, "the gate did not run", which halts that
machine's deployment. So a master one revision ahead of its evaluator
deploys nothing it cannot vouch for, and one behind reads what it knows.
Requests still refuse an unknown field, so neither service acts on part
of an instruction. The configuration files Nix renders for each service
are not messages, and refuse an unknown field as well.

A breaking change can stop the pipeline from deploying the end that is
behind, so the administrator delivers it by hand (§20.2). Targets that
are offline keep the older agent, so a request field the agent does not
know is added only after every target runs an agent that knows it.

## 16.33 The build host can hold a scheduler queue open on a receiver

| Reaches | a receiver's `nix-grpc-daemon`: the memory of the derivations a call names, and its idle exit, for as long as the call stays open |
|---|---|
| Bound | only the build host's certificate has `write` (§10.3); no build runs, because the receiver has no builder and no remote builder can join it; the dispatcher keeps at most 2²² entries and drops a caller's entries when its call ends; the unit's `MemoryMax` of 2 GiB; invariants I-13 (§18) |
| Accepted because | upstream refuses a daemon with no role, and `scheduler` is the role that runs nothing on its own |
| Revisit | if upstream accepts a daemon with no role, or a receiver is placed on a host that suspends (§6.3) |

A receiver runs `nix-grpc-daemon` with `roles = [ "scheduler" ]`
(§10.3; `library/nix/nixosModules/nix-grpc-store.nix`).
`SchedulerService::Schedule` accepts a `write` caller
(nix-grpc-store, `src/daemon/coordinator.cc:298-309`), and
`Dispatcher::onWant` keeps each derivation the call names and answers it
as unplaceable, since no worker can take it
(`src/daemon/dispatcher.cc:548-556`). `Dispatcher::clientGone` drops
those entries when the call ends (`:566-581`), and the dispatcher's
entries are capped (`src/daemon/scheduler.hh:785-788`). While the call is
open, `ScheduleReactor` holds an idle guard
(`src/daemon/sched-reactor.hh:207-228`), so the daemon does not reach
its idle timeout. That costs nothing on a receiver that does not
suspend; on one that does, it would keep the host awake through the
companion lock of §6.3 (`receiver.inhibitSleep`). The copy step makes no
`Schedule` call, so only a compromised build host or master (§16.3)
reaches this.

## 16.34 An owner can raise the priority of their own requests

| Reaches | the order in which the builders an owner may force, the `eval` builder and their own `deploy-<machine>` builders, start queued requests: an owner's request can start before an administrator's request queued earlier |
|---|---|
| Bound | the priority is part of a request the owner is already granted (§4.5.1), and grants nothing else; the machine pipelines an evaluation triggers take the `Triggerable`'s own priority and not the forced one; invariants I-16 (§18) |
| Accepted because | the order of the queue is a matter of time and not of authority: every request still goes through its scheduler, the signer and the agent, and an administrator can cancel or reprioritise any queued request |
| Revisit | if owners compete for the `eval` builder often enough that an administrator's run waits on them |

buildbot starts the highest-priority unclaimed request of a builder
first (`BasicBuildChooser._getNextUnclaimedBuildRequest`,
`buildbot/process/buildrequestdistributor.py:286-288`), and it offers
workers to the builders in the order of their highest pending priority
(`BuildRequestDistributor._defaultSorter`, `:430-450`). Every
`ForceScheduler` carries the `priority` field (§4.5.1), so an owner who
forces an evaluation with a high priority starts it before the
administrator's queued ones, and the `eval` builder is fleet-wide. What
the evaluation then does is unchanged: its machine pipelines are
triggered at the `Triggerable`'s priority
(`buildbot/schedulers/triggerable.py:92-93`), and the signer and the
agent decide what is signed and activated (§7.4, §12.4).

## 16.35 A zone cache that does not answer stops every deployment to its zone

| Reaches | every deployment to a machine of the zone while the harmonia of its receiver does not answer, the build host and a deployment by hand of a closure that is already on the target included |
|---|---|
| Bound | nothing is activated, and the refusal of the agent names the cache. The pipeline stops before the deployment in any case, because the copy and the root that come before it go to the same receiver (§3.3); invariants L-11 (§18) |
| Accepted because | a target other than the build host realises the paths that the fleet built from that cache only (§12.4), so it cannot be deployed to without the cache. A check that drops the substituter when the cache fails adds a code path for the one host that can be deployed to without it |
| Revisit | — |

The integrity check of §12.4 step 5 runs `nix store verify --recursive`
with the zone cache as its only `--substituter`
(`check_closure_integrity` in `clan_destiny.deploy_agent.provenance`;
the list is the agent's `substituters` setting). `CmdVerify::run`
opens every store that `--substituter` names before it checks a path
(`src/nix/verify.cc:66-68`). A cache that answers `nix-cache-info` with an
error, or does not answer, therefore fails the command, also when each
path of the closure verifies with the signatures of the local copy. A
receiver names no substituter for itself (§10.4), so this exposure does
not reach the receiver of the zone.

## 16.36 A receiver's copy that differs from the build host's stops the closures that contain it

| Reaches | every root registration and deployment of a closure that contains the path, in the zone of the receiver, until an administrator replaces the copy; on a target that holds such a copy, every deployment of that target |
|---|---|
| Bound | nothing is rooted or activated. `AddSignatures` refuses the signature and names the path, the key name and the reason, and `RegisterRoot` or the deployment fails naming the path (§12.11); invariants I-9, L-11 (§18) |
| Accepted because | a signature covers bytes. The copy that differs carries no signature of a key that the fleet trusts, and accepting it would make I-9 hold only for the paths that a receiver did not build itself. The copy exists only when a host built the path outside the pipeline and the build is not reproducible |
| Revisit | — |

The receiver keeps its copy because a copy does not transfer a path that
the destination holds (§10.2), and `copy-sigs` does not add a signature
whose NAR hash differs (`src/nix/sigs.cc:70-72`). §20.19 replaces the
copy with the build host's.

## 16.37 A drain holds back every new build until the longest running build ends

| Reaches | every build that is not a waited child, on every builder, from the start of the drain until the master runs again; the order and the number of the builds after the drain |
|---|---|
| Bound | no build fails and no request is lost: a pending request is a database row with no claim, and the master that starts again examines each builder (§4.1.1, §9.6); invariants L-14, L-16 (§18) |
| Accepted because | the alternative is a restart that ends every running build in RETRY, the deployment of the master's host included, and a deployment that runs again is the cost that the drain removes |
| Revisit | if the drains are long enough that pushes regularly wait for hours, for example with a cap on the length of a copy |

The drain starts only the children that a running build waits for
(§4.1.1), and no build of this design waits for its children (§9.4).
A push during the drain is recorded, and its evaluation waits. The drain
ends with the longest running build, and a copy to a zone cache can run
for hours (§10.1).

After the drain, the pending requests run in their usual order. Each
`build-*` and `deploy-*` request that the first run queued runs, with the
closure of that run. The held evaluation runs, and so does an evaluation
that a push added during the drain: buildbot decides a collapse only
when it adds a request (§9.6), and the two requests were added while
one was held and the other was not. The superseded check of §12.6 keeps
an older closure from replacing a newer one on a machine; an extra
evaluation costs its time on the build host.

A pending request for a builder that the new configuration removes stays
in the queue, as a request for an absent worker does (§12.6), until an
administrator cancels it.

No interface of this master cancels a drain (§4.1.1). An administrator
who does not want to wait ends the drain with `systemctl restart`, which
ends the running builds in RETRY (§20.4).

## 16.38 A switch that restarts PostgreSQL stops the master and its running builds

| Reaches | every build that runs on the master when a switch of the master's host restarts PostgreSQL, the deployment of that host included |
|---|---|
| Bound | the builds end in RETRY and run again on the master that the switch starts; the deployment of the master's host runs again, and evaluates its run again at once (§9.6); invariants L-7, L-15 (§18) |
| Accepted because | the master has no correct state while its database is down, and `requires` stops it before PostgreSQL stops |
| Revisit | if buildbot retries an operation on PostgreSQL after a lost connection |

The unit has `requires` and `after` `postgresql.target`, so systemd stops
the master before it stops PostgreSQL, and starts it after PostgreSQL
(§4.1.1). The state of the database stays consistent: the quick shutdown
marks each running build RETRY before the master exits.

`wants` in place of `requires` keeps the master running through the
restart of PostgreSQL, and that is worse. buildbot retries a database
operation only for the messages of MySQL and SQLite
(`Strategy.should_retry`, `buildbot/db/enginestrategy.py:52-57`), and
PostgreSQL uses that base strategy. A build that reaches the end of a
step while the database is down fails in `setBuildProperties`, and the
handler of that failure calls `setBuildProperties` again before it
finishes the build (`Build._start_next_step_impl`,
`buildbot/process/build.py:718-725`). The build then never finishes, and
it stays in progress until the master stops. A drain that waits for it
waits for ever (`BotMaster.cleanShutdown`,
`buildbot/process/botmaster.py:158-224`).
