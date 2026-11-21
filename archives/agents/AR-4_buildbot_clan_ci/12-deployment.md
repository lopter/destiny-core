<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 12. Deployment

This section specifies what a machine accepts for activation, how the agent
that decides it is reached, and how an activation runs to completion.
The agent runs on every deployable machine and on every receiver.

The agent is the package `library/python/deploy-agent` of destiny-core
(`clan_destiny.deploy_agent`, program `clan-destiny-deploy-agent`). The
NixOS module is `library/nix/nixosModules/ci/deploy-agent.nix` of
clan-destiny (options `clan-destiny.ci.deploy-agent.*`). The option
`enable` defaults to `ownership.isDeployable <hostName>`
(`library/nix/ci/ownership.nix`): a machine that the clan builds and that
has a zone cache. The module asserts that a receiver enables the agent.

Invariants: K-5 (§18).

## 12.1 Why the privileged step cannot be narrowed by its argument

`switch-to-configuration` takes **no** path argument. `OUT`, `TOPLEVEL`,
`INSTALL_BOOTLOADER` and `PRE_SWITCH_CHECK` are set into the binary by
`wrapProgram --set` in `system.activatableSystemBuilderCommands` (nixpkgs,
`nixos/modules/system/activation/switchable-system.nix:54-66`), inside the
closure, and `do_system_switch` reads them from its environment
(`pkgs/by-name/sw/switch-to-configuration-ng/src/main.rs:1763-1774`).
Running `<path>/bin/switch-to-configuration switch` therefore executes code
from `<path>` with an environment from `<path>`.

Structural validation of the argument is not possible, and upstream does
not claim otherwise: clan's `test -e <path>/nixos-version`
(clan-core, in `_nixos_activate`, `clan_lib/machines/update.py:426`) and
nixos-rebuild's `test -f` (nixpkgs,
`nixos-rebuild-ng/src/nixos_rebuild/nix.py:659`) are
mistake detectors, and a missing `$OUT/activate` is explicitly tolerated
(`main.rs:2231-2238`).

So there is no non-parameterisable helper for a deployment: the parameter
*is* the code. The only available narrowing is on the parameter's
**provenance**, which is what §7 produces and §12.4 checks.

## 12.2 Why a store path name is not enough, and why a signature name is not either

This subsection establishes which nix facts the policy of §12.4 rests on.

Invariants: I-7 (§18).

`require-sigs` is path-name authorisation, not content containment. An
unprivileged local user can place arbitrary bytes in the store two ways.
`nix-store --add` is content addressed and its `Op::AddToStore` has no
trust check. An ordinary local build produces an input-addressed path with
`ultimate = true`, set by `DerivationBuilderImpl::registerOutputs` (nix,
`src/libstore/build/derivation-builder-impl.cc:640`), and signs it with
whatever `secret-key-files` holds, through `Store::signPathInfo`
(`src/libstore/store-api.cc:1254-1265`, called at
`derivation-builder-impl.cc:641`); it is unsigned only when that setting
is empty.

The *name* part of a store path is chosen by whoever creates it. A local
user on a machine can therefore produce
`/nix/store/<ownhash>-nixos-system-<thatmachine>-<label>` with contents of
their choosing. Since the owner of a machine has root on it (§15.2), a
name check alone is forgeable.

A signature **name** is forgeable in the same way. `LocalStore::addSignatures`
(`src/libstore/local-store.cc:1642-1657`) inserts the strings it is given
and commits, with no verification at all, and `performOp`,
`case WorkerProto::Op::AddSignatures` (`src/libstore/daemon.cc:948-955`)
carries no trust gate, unlike its neighbours
`case WorkerProto::Op::VerifyStore`, which raises "you are not privileged
to repair paths" (`daemon.cc:941`), and `case WorkerProto::Op::AddBuildLog`,
which raises "you are not privileged to add logs" (`:1056`). Any local user who may
talk to the daemon can therefore attach the string
`clan-admin-1:<anything>` to a path they built. Only `checkSignature`
decides anything. A verifier must verify, and must never compare the name
part of a signature.

`nix store verify` is the way to reach that verification, with two flags
that are not optional.

`--sigs-needed 1` is what disables the `ultimate` shortcut. Without it,
`CmdVerify::run`'s `if (info->ultimate && !sigsNeeded) good = true` trusts
a path for having been built locally (`src/nix/verify.cc:121`), which is
exactly the
property an unprivileged local build would abuse. With it, `ultimate` is
not read at all, and this design does not read it either. On a system
closure of which this machine built a part, with `--sigs-needed 1` and
only `cache.nixos.org-1` trusted, the command exits 2 and names each
untrusted path; without the flag it exits 0.

`--recursive` is needed because the command checks one path by default:
`BuiltPathsCommand`'s `--recursive` flag sets a member that is false
unless given (`src/libcmd/command.cc:204-210`).

Two limits of the command shape §12.4.

It trusts a content-addressed path on the strength of its own
descriptor: in `CmdVerify::run`, `isContentAddressed` short-circuits
`validSigs` to the maximum before any signature is examined
(`verify.cc:139-140`). The descriptor is self-validating, because
`ValidPathInfo::isContentAddressed` (`src/libstore/path-info.cc:108-123`)
recomputes the path from it and requires equality, so this is not a
forgery of content. It is a bypass of the *signing policy* decision: `nix-store --add`
produces such a path with a name of the adder's choosing, so a recursive
verification on its own would pass a hand-added toplevel. Step 3 of
§12.4 is what refuses it.

Splicing a content-addressed path *inside* an otherwise good closure
buys nothing, and the reason is reference binding rather than step 3. A
non-content-addressed path's references are inside its signed
fingerprint, `ValidPathInfo::fingerprint` (`path-info.cc:49-56`), and a
content-addressed path's are inside its validated descriptor,
`ValidPathInfo::contentAddressWithReferences` (`path-info.cc:71-106`), so
the graph
below a signed toplevel is committed to by hash at every edge.

And it consults substituters for signatures the local copy lacks, in
`CmdVerify::run`'s loop over `substituters` (`verify.cc:144-156`),
verifying each one against the supplied keys and
against the **local** path info, because `doSigs` closes over it. That is
useful rather than harmful: a path this machine built before it was ever
deployed to is vouched for by the zone cache instead of being refused,
and a hostile cache cannot forge a signature, because one covers the
fingerprint of the path it is made over. A cache can also claim a path
is content addressed, which raises `validSigs` with no signature at all
(`verify.cc:149-150`); the claim is checked by recomputing the path from
the descriptor, which an input-addressed path cannot satisfy, so it
reaches only a path that is content addressed in fact.

`--option require-sigs false` over a daemon connection is a no-op even
for root: enforcement reads the per-store `LocalStoreConfig::requireSigs`
(`src/libstore/include/nix/store/local-store.hh:102-106`), whose default
`LocalStoreConfig::getDefaultRequireSigs` snapshots the global setting
when the store is constructed (`src/libstore/local-store.cc:99-102`),
while a trusted client's override in `ClientSettings::apply` only moves
the global (`src/libstore/daemon.cc:302`). The real trusted-user bypasses
are `--no-check-sigs`, a protocol field the daemon clamps for untrusted
clients in `performOp`, `case WorkerProto::Op::AddMultipleToStore`
(`src/libstore/daemon.cc:539-540`) and `case WorkerProto::Op::AddToStoreNar`
(`:978-979`), and
`--option trusted-public-keys`, which does reach the daemon's verifier
because `LocalStore::getPublicKeys` is lazy
(`src/libstore/local-store.cc:1056-1062`).

## 12.3 The transport

This subsection specifies how the agent is reached and what a request and a
reply carry.

Invariants: I-11; L-11, the last-sentinel rule; K-6, the request and reply
tolerance (§18).

The agent is reached over ssh as root, with keys restricted to one command
each. There are two keys, because two different hosts call the agent for
two different reasons, and one of them is the host a compromised master
already has command execution on (§3.6).

The agent's NixOS module (`deploy-agent.nix`, `authorizedKeyLine`) writes
this line in root's `authorized_keys` on every machine that runs the
agent:

    restrict,command="/nix/store/...-clan-destiny-deploy-agent-0.0.1/bin/clan-destiny-deploy-agent --config /nix/store/...-clan-destiny-deploy-<hostName>.json serve --allow ping --allow deploy" ssh-ed25519 AAAA...

and, on a receiver only, this line:

    restrict,command="/nix/store/...-clan-destiny-deploy-agent-0.0.1/bin/clan-destiny-deploy-agent --config /nix/store/...-clan-destiny-deploy-<hostName>.json serve --allow ping --allow register-root --allow add-signatures" ssh-ed25519 AAAA...

The first key is the master deploy key and the second key is the builder
deploy key (§12.8). The keys have no comment.

`--config` is on the command and not in the environment. The command
group requires it (`clan_destiny/deploy_agent/__init__.py`, `main`), and
sshd passes no environment to a forced command unless
`PermitUserEnvironment` is set, which it is not. The environment variable
of the option, `CLAN_DESTINY_DEPLOY_AGENT_CONFIG`, serves the worker on
the build host (§12.11) and an operator who runs the agent by hand. The
argument is the store path of the rendered policy (§12.4), pinned for the
same reason the program is.

`serve` has no default for `--allow`: without the option, the agent
refuses each operation (`commands/serve.py`).

`restrict` covers no-pty, no-port-forwarding, no-agent-forwarding and
no-user-rc. The command pins the **store path** and not
`/run/current-system/sw/bin/clan-destiny-deploy-agent`, which is what the
backups agent uses (destiny-core,
`library/python/toolbelt/toolbelt/commands/backups.py`, `FORCED_COMMAND`):
during a half-completed switch the profile symlink is in motion, and the
agent must be a determinate binary.

There is no `from=`, on purpose. `restrict` and the forced command bound
what a key can ask for; the agent bounds what it can get. §16.22 says what
a leaked key still reaches and why an address pattern would not narrow it.

The split is what keeps the two powers apart. The copy step runs on the
build host, so the key that it uses is readable by the worker account,
and §16.3 grants a compromised master command execution as that account.
A single key would therefore give the master the power to activate a
system on every machine in the clan. The builder's key is authorised only
on the receivers, and can only pin a garbage collection root and add a
signature that verifies (§12.11). The master's key can activate, and is
not on the build host.

The agent checks the operation against the set that the forced command of
the key names, and refuses an operation outside it with the error
"`<op>` is not an operation this key may ask for (allowed: `<set>`)"
(`dispatch.py`, `handle`). The forced command normally makes that
unreachable. The agent checks anyway, because sshd choosing the wrong
command is a configuration mistake, while a request outside the set is a
caller trying something.

### The wire format

A request is one newline-terminated JSON object on standard input, for
every operation. The agent refuses a line longer than 4 MiB before it
parses it (`protocol.py`, `MAX_REQUEST_BYTES`, `decode_request`);
`add-signatures` sets the bound (§12.11). An empty line fails with "no
request on standard input".

    {"v":1,"op":"deploy",
     "toplevel":"/nix/store/...-nixos-system-nsrv-sfo-quark-25.11",
     "action":"switch",
     "request_id":"buildbot/4711/clan-deploy"}

Both ends build and read this through one module. The requests are a
discriminated union on `op` in `clan_destiny.deploy_agent.protocol`
(`PingRequest`, `DeployRequest`, `RegisterRootRequest`,
`AddSignaturesRequest`), and the orchestrator imports that module rather
than assembling the object itself: `op` comes with the type, and a
`toplevel` that is not a store path fails on the orchestrator before the
connection is made. The agent validates the same models again on arrival,
because this end being wrong is a mistake while that end being wrong is an
attack. §13.7 is why the dependency runs that way and not the other.

`op` is required on the wire even though the model defaults it. The
discriminator is read out of the payload, so an untagged request is
refused, which is what makes the `--allow` set of the forced command
meaningful.

The models constrain each field:

| Field | Constraint |
|---|---|
| `v` | the literal 1 (`PROTOCOL_VERSION`) |
| `toplevel`, and each key of `signatures` | `StorePath`: `^/nix/store/[a-z0-9]{32}-[^\s/]+$`, and not a name that ends with `.drv` |
| `machine` | `MachineName`: `^[a-z][a-z0-9-]{0,63}$` |
| `action` | `boot` or `switch` |
| `request_id` | at most 200 characters |
| a signature | `Signature`: `^[A-Za-z0-9][A-Za-z0-9._-]*:\S+$`, at most 512 characters; each entry of `signatures` has one signature or more |

A `.drv` path is refused because the agent realises a path before it
checks the signatures, and `nix-store --realise` builds a `.drv`: without
the refusal, a caller can run a build on the target.

This is **not** the netstring framing the evaluator's and the signer's
sockets use (§13.12), and that is deliberate. The reply below is read
out of an SSH session's output, beside whatever else that session
wrote, and a length-prefixed frame there would cost the one property
that makes it readable by a person. What this request is trusted on is
the forced command above and the checks of §12.4, neither of
which the framing contributes to.

The backups agent carries its request in `SSH_ORIGINAL_COMMAND`
(destiny-core, `library/python/backups/clan_destiny/backups/sshd_agent/command.py`)
because rsync's `--server` argv must be validated there. A deployment has
no argv to preserve, so framing on standard input is used instead: no
shell quoting is involved, and the format extends without a marker codec.

The fields of a `deploy` request:

| Field | Source |
|---|---|
| `toplevel` | the wire. The agent cannot derive it |
| `action` | the wire. `boot` or `switch`. The pipeline sends `switch`; `boot` is for an administrator who sends a request by hand to a machine awaiting a reboot window |
| `request_id` | the wire. Opaque, never interpreted. For `deploy` and `add-signatures`, the agent writes it on standard error before the work, as `clan-destiny-deploy[<request_id>]: ...` |

Everything else is **re-derived locally**, following the principle of the
backups agent that the caller asserts nothing about itself:

| Re-derived | From |
|---|---|
| the machine name | `networking.hostName`, in the agent's Nix-rendered policy file (`machine`) |
| the accepted signing policies | the same file (§7.8) |
| the signing policy that produced this closure | which accepted key's signature verified, mapped back through the accepted-key table |
| the generation | the system profile, after it is set |
| the label | `<toplevel>/nixos-version` |
| the caller | not derived and not used: each key has its own set of operations, and the caller is the party this design distrusts |

The request models forbid unknown fields (`extra="forbid"`). A `deploy`
request carrying a `machine`, `ref`, `policyName` or `signer` field is
therefore **rejected**, not ignored. A field that is accepted and ignored
becomes a field that something later trusts.

The response is the work's output, for the human reading the build log,
the exit status for pass or fail, and one final sentinel line on
standard output. The realise's standard error is the session's own. The
activation runs detached from the session (§12.5) and writes to the
journal, and the agent relays that journal while it waits, as long as the
session is there to read it:

    clan-destiny-deploy: {"machine":"nsrv-sfo-quark","signer":"clan-admin-1",
     "signer_policy":"admin","op":"deploy","generation":42,
     "label":"25.11.20261022.abc1234","action":"switch"}

The reply is a discriminated union too, one model per operation, and the
orchestrator reads it through the same module it built the request with
(`find_result`, `decode_result`):

| `op` | Model | Reports, beyond `machine` |
|---|---|---|
| `ping` | `PingResult` | `accepted_keys`: the sorted names of the live keys this machine activates from; on a receiver, `zone_accepted_keys`: for each machine of its zone, the sorted names of the keys that machine is rooted under. On a host that is not a receiver, `zone_accepted_keys` is null |
| `deploy` | `DeployResult` | `generation`, `label`, `action`, `signer`, `signer_policy` |
| `register-root` | `RegisterRootResult` | `root`, `signer`, `signer_policy` |
| `add-signatures` | `AddSignaturesResult` | `added`, `refused`, `unsigned` (§12.11) |

`machine` is the name of this machine, or the named machine for
`register-root` and `add-signatures`.

A reply states every fact its operation produces, and a reply missing
one is refused with a reason rather than read as a null. The one
exception is a field that a reply gains: it has a default that means "not
reported", so that an orchestrator that is one release newer still reads
the reply of an older agent. `ping`'s `accepted_keys` and
`zone_accepted_keys` are such fields, and `check-agents` (§12.10) reports
a machine whose agent does not report them rather than reading the default
as an empty set. The same reasoning in the other direction is why an
unknown field in a reply is ignored (below).

`generation` and `label` are two different facts and both are reported:
the generation is what a boot menu shows, the label is what identifies the
build. `root` is a third number and is neither of them. It is a
retention slot on a receiver, so `register-root` reports it under its own
name and the orchestrator checks which reply it got. `signer`
names the keys whose signature verified, sorted and joined with commas,
and `signer_policy` names the signing policies they belong to, in the same
form, which is what the key actually means.
Both are reported because a closure legitimately carries two keys of one
signing policy during a rotation (§7.9), so the key alone is ambiguous to
read while the signing policy is not.

An unknown field in a reply is ignored (`extra="ignore"`), where an
unknown field in a request is refused, and the asymmetry is deliberate.
Refusing an unknown request field is what stops a caller smuggling one the
agent would ignore and something later would trust; a reply travels to the
party this design distrusts, so refusing one there protects nothing.
Ignoring it is also what lets an agent that reports one more fact be
deployed before the orchestrator that reads it. The two are separate
closures on separate machines, upgraded machine by machine, so that
order is not something either end chooses.

An error is a single line on standard error: the sentinel, then a JSON
object with the one field `error`, and exit status 1 (`dispatch.py`,
`_fail`, as `_fail` in the backups agent's `sshd_agent/command.py`):

    clan-destiny-deploy: {"error":"Authorization failed: ..."}

A check of §12.4 that fails gives an error that starts with
"Authorization failed: ". The sentinel is declared once, `SENTINEL` in
`protocol.py`, beside the serialiser that writes it and the matcher that
finds it.

**The reply is the last sentinel line, not the first.** What precedes it
on standard output is the activation's journal, which the closure being
activated writes, so a closure can print a line that looks like a reply.
The agent writes its own after that work has finished, so the matcher
takes the last line and an earlier one is never read.

No correlation protocol is needed: one activation step is one ssh
connection is one stream, so buildbot already owns it. `request_id` exists
so that the output of the agent can be matched to a build, and it
is `buildbot/<build number>/<step name>` for an activation
(`buildbot/4711/clan-deploy`) and
`buildbot/<build number>/<step name>-<machine>` for a receiver's operation
(`buildbot/4711/nix-register-root-nsrv-sfo-quark`). The
machine is in the second and not the first because a receiver serves
several and the reply is about one of them, while on a target the machine
is the host that answers.

## 12.4 The policy

This subsection specifies which closure a machine activates: the rules the
agent applies, in the order it applies them.

Invariants: I-7, step 4; I-8, steps 2 and 3; I-9, step 5 (§18).

The agent runs as root, because the forced command is in root's
`authorized_keys`. It drops to the unprivileged `clan-destiny-deploy` user
(§15.1) for the realise step, and only that step.

The steps are numbered by what they establish, and they do not run in
that order. The name half of step 2 runs first, before the realise,
because it needs neither the store nor the closure: realising first would
let a caller holding the deploy key make this machine fetch any path
signed by any key in its `trusted-public-keys` before a single rule had
run. The `etc/hostname` half of step 2 runs after step 4, because it
opens a file inside the closure, `is_file()` follows symlinks, and a NAR
may point one anywhere, so an unverified closure could make root read a
file of its choosing. The order is therefore: name, 1, 3, 4, hostname, 5,
6 (`dispatch.py`, `_deploy`; `provenance.py`, `_verify_as`). The name
check runs a second time after the realise, with no effect.

1. **Realise, unprivileged.**
   `nix-store --realise --add-root <home>/deploying <toplevel>`, as
   `clan-destiny-deploy` (`activate.py`, `realise`). `<home>` is
   `unprivilegedHome`, `/var/cache/clan-destiny-deploy`. The closure is
   substituted from the zone's harmonia (§10.4). Nothing is pushed from the
   master.

   The root holds the closure from the realise until the system profile
   does. Without it the realise's temporary roots end with the realise,
   and the closure is unrooted through the verification and the
   activation; a collection in that window takes it, whatever its age
   (§10.5). An indirect root needs no trusted client: `Op::AddIndirectRoot`
   has no trust gate, and `addPermRoot` only requires the link to be
   outside the store.

   The privilege drop bounds what the realise can do, and it makes the
   daemon's `require-sigs` apply to everything the realise **fetches**:
   an untrusted client cannot pass `--no-check-sigs`, which is clamped,
   and cannot override `trusted-public-keys` (§12.2). As root both would
   be available. The module puts the account in `nix.settings.allowed-users`
   and not in `trusted-users`.

   It is not a check on a path that is already valid.
   `PathSubstitutionGoal::init` returns success immediately for a valid
   path (`src/libstore/build/substitution-goal.cc:37-40`) and `copyPaths`
   subtracts the valid set before transferring anything
   (`src/libstore/store-api.cc:1030-1035`), so nothing calls `addToStore`
   and no signature is examined. A local user who built the path, or
   added it, has therefore already defeated this step. The checks that
   follow are the ones that stop them, and step 5 is the only one that
   covers a path which was already present.

2. **Check the name.** The toplevel's store-path name must start with
   `nixos-system-<this machine's hostName>-` (`check_name`), and
   `<toplevel>/etc/hostname` must contain the machine name
   (`check_hostname_file`). The name is inside the signed fingerprint,
   `ValidPathInfo::fingerprint` (`src/libstore/path-info.cc:49-55`). The
   toplevel's derivation is named `nixos-system-${config.system.name}-…`
   (nixpkgs, `nixos/modules/system/activation/top-level.nix:60`), and the
   option `system.name` defaults to `networking.hostName` (`:286-287`).
   `environment.etc.hostname` is written from `networking.hostName` too
   (`nixos/modules/tasks/network-interfaces.nix:1811-1813`), which is why
   the two agree.

   `system.name` is an overridable default rather than an invariant, so
   the cross-check against the closure's own `etc/hostname` is what makes
   the pair load-bearing. The name is taken
   from the path's last component, so a store directory containing a
   hyphen cannot shift the split. The prefix ends with a hyphen, which
   keeps `quark` from matching `quarks` and not from matching
   `quark-2`: a machine name that extends another with a hyphen, as
   `straylight-darwin` extends `straylight`, passes the prefix of the
   shorter one, and the `etc/hostname` cross-check is what refuses it.
   Alone this is forgeable (§12.2); combined with step 4 it binds the
   closure to this machine.

3. **Check that the toplevel is input addressed.** The `ca` field of
   `nix path-info --json --json-format 1 <toplevel>` must be null
   (`check_input_addressed`). `nix store verify` trusts a content-addressed
   path with no signature at all (`CmdVerify::run`, `verify.cc:139-140`),
   and `nix-store --add` lets any local user
   choose such a path's name, so this is what keeps step 4 meaningful.

4. **The signing policy binding, on the toplevel.** At least one
   signature must verify against one of the accepted signing policy
   public keys of the machine the closure is for: this machine's own,
   on this path, and §12.7's on the other one. The accepted keys are the
   `live` versions of the policies that cover the machine (§7.9); a
   `retired` key binds nothing. The check (`check_policy_signature`) runs
   `nix store verify --sigs-needed 1`
   once per accepted key, with only that key trusted and no substituter
   consulted, so the answer names *which* signing policy produced the
   closure rather than only that some key matched. This invocation does
   not pass `--no-contents`, so nix also hashes the toplevel. A machine
   accepts one key for each policy normally and two during a rotation
   (§7.9), so the cost is bounded and small. This is the authorisation
   decision. When no key verifies, the error names the accepted key names
   and the signature names that the path carries, marked as unverified.

   Every invocation also passes `--option secret-key-files ""`, and that
   is what makes the key list exclusive. `getDefaultPublicKeys`
   (`src/libstore/keys.cc:18-26`) unions `trusted-public-keys` with the
   public half of every readable `secret-key-files` entry, and the agent
   runs as root. A machine that holds a nix signing key also signs
   everything it builds locally with it, through `Store::signPathInfo`
   (`src/libstore/store-api.cc:1254-1265`). Without the option, an
   unprivileged user on such a machine could build a derivation named for
   that machine, carrying any `bin/switch-to-configuration` they like,
   and its output would be input addressed, correctly named and signed by
   a key this check trusts. The option is therefore the
   difference between the signing policy binding holding and not
   holding. §7.8 keeps the signing policy keys out of that setting
   against the same hazard, and the two measures are independent.

5. **Closure integrity.** `nix store verify --recursive --sigs-needed 1`
   over the whole closure, against the **integrity set**, with the zone
   cache named through repeated `--substituter`
   (`check_closure_integrity`). That flag is the only
   source of this command's substituter list: `CmdVerify`'s `--substituter`
   handler fills `substituterUris` (`src/nix/verify.cc:35-41`), and `run`
   opens exactly those (`:66-68`); it never reads `settings.substituters`,
   so naming the cache
   in nix.conf would not reach it and a path this machine built before it
   was ever deployed to would be refused rather than vouched for. A zone
   cache that does not answer fails this step (§16.35). Each invocation of
   `nix store verify`, in step 4 and in this step, passes
   `--option narinfo-cache-positive-ttl 0` and
   `--option narinfo-cache-negative-ttl 0`: nix keeps a narinfo it read
   for 30 days by default, and a lookup that found nothing for an hour
   (`ttlPositive`, `ttlNegative`, nix
   `src/libstore/include/nix/store/globals.hh:56-77`). A narinfo read
   before `add-signatures` repaired the zone cache's copy (§12.11), or a
   miss before the copy brought the path, would keep the path refused
   for that long. Each invocation also passes `--option substituters ""`:
   `nix store verify` realises its arguments, and this option stops it
   from fetching them. `--substituter` is a different setting, so the
   recursive check still reads its caches.

   The substituter list is the option `substituters` of the agent. Its
   default is the zone cache of the machine,
   `http://build-cache-<zone>.<tailnetDomain>/` (`ownership.buildCacheOf`),
   and the empty list on the cache host of the zone, whose store is that
   cache. The module asserts that a machine other than that cache host
   names one cache or more.

   The integrity set is one set for the whole fleet: every `live` and
   `retired` key of every signed policy
   (`ownership.integrityTrustedPublicKeys`), plus `cache.nixos.org-1`. It
   is the option `integrityKeys`, the same on every deployable machine, in
   the agent's policy file and in
   `nix.settings.trusted-public-keys`, and it is the same whichever
   machine a closure is checked for.

   It has to contain `cache.nixos.org-1`, because most of a system
   closure is substituted and those paths carry no clan signature. It has
   to contain every policy's keys, and not only this machine's, because a
   path the fleet built is often shared by machines of different
   policies, and a cache host keeps the signature of whichever policy
   copied it there first: a later copy skips a path the receiver already
   holds (§10.2), so the second policy's signature never crosses. A
   per-machine set would refuse such a path on every machine that does not
   accept the first policy, at its receiver's root registration and at its
   own realise, for as long as the path stays rooted. Trusting every policy
   for bytes concedes no authority: each policy signature is made by
   `nix store sign` over the build host's store (§7.4), which signs that
   store's own hash for the path, so every policy that signed a path
   attests the same bytes. The cost of one fleet-wide set is in §16.

   The agent passes `--no-contents` in this step, because re-hashing the
   closure reads all of it from disk and the signatures already cover the
   hashes. nix itself verifies contents unless the flag is given
   (`src/nix/verify.cc:15`).

   This is not the same check as step 4 and cannot replace it. A
   recursive check against the integrity set establishes integrity and
   never a policy. It is still worth running, because a path that is
   already valid in the store is never re-verified: nothing calls
   `addToStore` for it at all, since `PathSubstitutionGoal::init` returns
   success immediately (`src/libstore/build/substitution-goal.cc:37-40`)
   and `copyPaths` subtracts the valid set
   (`src/libstore/store-api.cc:1030-1035`). Step 5 is the only check that
   covers such a path.

   Each non-zero exit status of `nix store verify` is a refusal. The
   status is a bitmask (1 corrupt, 2 untrusted, 4 not valid), and a usage
   error also gives 1.

6. **Activate**, as root, in one transient unit (§12.5), in this order:
   - `nix-env -p /nix/var/nix/profiles/system --set <toplevel>`;
   - `<toplevel>/bin/switch-to-configuration boot`;
   - `<toplevel>/bin/switch-to-configuration switch`, unless `action` was
     `boot`.

The accepted signing policy keys, the integrity keys, the substituters and
the machine name come from the target's own NixOS configuration. The
module renders them to a JSON policy file with `writeConfig`, a passthru
of the agent's package (`library/python/deploy-agent/package.nix`), which
runs `clan-destiny-deploy-agent --config <file> validate-config` in the
check phase of the file, so a policy that is not valid fails the build of
the machine. The master cannot reach the file, which is the point. The
module also installs the file at `/etc/clan-destiny/deploy-agent.json`
and exposes its store path as the read-only option `policyFile`.

The policy file (`config.py`, `Config`; camel case names, unknown fields
refused):

| Field | Content | Default |
|---|---|---|
| `machine` | `networking.hostName` | |
| `acceptedKeys` | a list of `{name, key, policyName}`: the live keys of the policies of this machine (`ownership.acceptedKeysOf`) | |
| `integrityKeys` | a list of `<name>:<body>` public keys | |
| `substituters` | the caches of step 5 | empty |
| `zoneMachines` | on a receiver: machine name -> a list like `acceptedKeys` (`ownership.zoneMachinesOf`, `ownership.acceptedKeysOf`) | empty |
| `lockPath` | the lock file of §12.5 | module: `/run/clan-destiny-deploy.lock` |
| `lockWaitSec` | the bound of §12.5 | 600 |
| `gcRootsDir` | the directory of §12.7 | `/nix/var/nix/gcroots/clan-destiny` |
| `generationsKept` | the roots kept for each machine (§12.7), 2 or more; the module accepts 2 to 64 | 3 |
| `unprivilegedUser` | the account of step 1 | `clan-destiny-deploy` |
| `unprivilegedHome` | the home of that account | `/var/cache/clan-destiny-deploy` |

The two key sets are separate fields, because merging them would turn
"signed by anyone we substitute from" into "may be activated here". The
validation refuses a policy file:

- with no accepted key, because nothing could be deployed to the machine.
  The module asserts the same and names the remedy: an owner, or an
  `acceptedSigningPolicies` list, in the ownership instance;
- with a zone machine that has no key, because no closure could be rooted
  for it;
- in which an accepted key, of the machine or of a zone machine, is
  missing from the integrity set, because the paths a deployment
  introduced carry policy signatures and nothing else;
- with a key name or a key body outside the pattern of a nix public key.
  The agent gives nix the keys as one string with spaces, so a space in a
  key would add a second trusted key.

A receiver's `zoneMachines` table is a third key set and not a copy of
either of the two above: for each machine of its zone, the keys **that**
machine accepts. Step 4 of §12.7 is what reads it.

The agent has two more commands that change nothing: `verify <toplevel>`
runs steps 2 to 5 for this machine on a closure that is in the store, and
`validate-config` prints the machine, its policies and its zone machines.

## 12.5 Activation mechanics

This subsection specifies how an activation runs, and how two of them are
kept apart.

Invariants: L-6, L-7 (§18).

`switch-to-configuration` refuses to run as anything but root: its `main`
calls `do_system_switch` only when `geteuid()` is 0
(`main.rs:2702-2724`). `nix-store --realise` needs no root. Setting the
system profile does, because the profile directory is root-owned, and it
is done by the caller rather than by `switch-to-configuration` (compare
nixpkgs `nixos-rebuild-ng/src/nixos_rebuild/nix.py:648-694`).

The privilege drop uses `subprocess.run(user=, group=, extra_groups=[])`
rather than a `preexec_fn`, which is documented as unsafe in a process
with threads and does the same work by hand. The environment is replaced
and not inherited. nix needs a writable home: it creates
`getCacheDir()/eval-cache-v6` and throws if it cannot
(`nix/src/libexpr/eval-cache.cc:78-79`), and the fetcher, git, tarball and
narinfo caches all live under `$XDG_CACHE_HOME`. Root's `HOME` is not
writable by the unprivileged user, so inheriting it would make every
realise fail on a cache write. The agent therefore passes `HOME` as
`/var/cache/clan-destiny-deploy` and `XDG_CACHE_HOME` as its `.cache`
sub-directory, with the agent's own `PATH` and `TERM=dumb`, and gives the
subprocess that directory as its working directory as well, because
sshd runs the forced command with root's home as the current directory
and the dropped account cannot read it.

The directory is created by a `systemd.tmpfiles` rule, with mode 0700 and
the account as owner and group, rather than by `createHome`, so that one
mechanism applies its owner and its mode
rather than two disagreeing on every boot. `/var/cache` is where the
content belongs, since nix can refetch all of it and the host may
reclaim it. The uid and the gid of the account come from
`config.lib.clan-destiny.usergroups`, which destiny-config provides.

`boot` runs the pre-switch checks, `$INSTALL_BOOTLOADER` and a `syncfs`,
then `do_system_switch` exits on `Action::Boot` before any unit work
(`main.rs:1843-1861`). `switch` adds
`$OUT/activate` and the unit reconciliation (`:2231-2244`). Running `boot`
first is what guarantees that a bootable generation exists even if the
switch fails; the bootloader write is also what makes `boot` persistent
where `test` is not (`main.rs:256-275`).

The activation is one transient unit, detached from the session.
Setting the profile, writing the boot entry and switching run as one
service (`activate.py`, `run_unit`, `activation_argv`):

    systemd-run --wait --collect --quiet --no-ask-password \
      --service-type=exec --unit=clan-destiny-deploy-<machine> \
      [--setenv=LOCALE_ARCHIVE=<the agent's value>] -- \
      /bin/sh -euc '<the three commands>' clan-destiny-deploy \
        <nix-env> <toplevel> <action>

The three commands read their arguments as positional parameters, so no
value is spliced into the script, and `nix-env` is the absolute path that
the agent finds on its own `PATH`, because a transient unit inherits the
service manager's environment and not the agent's. The package wraps the
program with `nix`, `openssh` and `systemd` first on its `PATH`, and the
module builds the package with `config.nix.package`: as root,
`nix store verify` and `nix-env` open the local store directly, so they
must be the version of the daemon. `LOCALE_ARCHIVE` is passed on
when the agent has it, as clan does (`clan_lib/machines/update.py:479-480`);
the wrapper of §12.1 sets it as well when the closure has locales
(`switchable-system.nix:61-65`, the `i18n.glibcLocales` case).

Before it starts the unit, the agent reads `<toplevel>/nixos-version` for
the label. A closure without that file is refused as "not a system
closure".

The unit is not given the session's standard streams. With `--pipe` it
would be, and the sequence would then depend on the connection that
started it: when the session ends, every write to those streams fails,
and a program that stops on a write error can stop between the boot
entry and the switch. Without them the unit writes to the journal, and
the sequence is the same whether anyone is still watching. The agent
follows the unit's journal while it waits, with
`journalctl --unit=<unit>.service --since=@<start> --follow --output=cat`,
and copies it to its own standard output; a write that fails because the
session went away stops the copying and nothing else. The copy continues
for one second after the unit stopped, because the journal can be late.
`systemd-run --wait` exits with the
service's own status, a clean exit per `SuccessExitStatus=` being 0
(systemd-run(1), EXIT STATUS, systemd 262), so the agent reads the
activation's result off it. A non-zero status fails the request with
"the activation exited `<status>`; its output is in
`journalctl -u clan-destiny-deploy-<machine>`". The agent's reply comes
after the unit has stopped, and carries the profile generation it then
reads from the link of `/nix/var/nix/profiles/system`.

Two deployments of one machine arrive over two ssh sessions, and two
activations would reconcile units against one system profile and leave
the machine in neither closure. Two things keep them apart. The agent
takes an exclusive lock on `/run/clan-destiny-deploy.lock` around the
realise, the verification and the activation, so the two never
interleave their roots on the closure being realised, and a slow
deployment cannot activate an older closure after a fast one activated a
newer closure.

The lock is a file lock held by the agent's process, so it ends when that
process ends; the unit does not, and the unit's **fixed name** is the
second guard. systemd
refuses to start a transient unit whose name is in use, and the agent
checks for an active `clan-destiny-deploy-<machine>.service`
(`systemctl is-active --quiet`) before it starts
one, so an agent whose session dropped and exited while its switch went
on is followed by a wait, not by a second switch. `--collect` frees the
name once the unit has stopped, whether it succeeded or not. The lock is
under `/run` because it has no reason to outlive a boot, and root
creates it on demand, with mode 0600.

**A deployment that finds either held waits, for a bounded time, and is
then refused.** The bound is `lockWaitSec` of the agent's configuration,
ten minutes by default, applied to the lock and to the unit each. The
master runs one deployment of a machine at a time (§12.6), so what is
found held is a deployment an administrator started by hand, or the tail
of one whose session the master timed out; either usually ends within
minutes, and refusing at once would fail the next deployment for having
arrived a moment early. The agent polls each second. While it waits, it
writes "clan-destiny-deploy: waiting up to `<n>`s for `<what>`" on
standard error when it starts, and "clan-destiny-deploy: still waiting
for `<what>`" every 30 seconds after, so the
deploy step's silence timeout does not fire on the wait. The
step's `maxTime`, `deploy.activateMaxTimeSec` in the codebase settings,
two hours by default, stays above the two waits. A caller is never queued
beyond the
bound: a holder that is stuck is the administrator's to look at, and a
refusal names what was held.

There is **no rollback**, and no health check. Recovery is the previous
generation in the boot loader, which step 6's ordering guarantees exists.
clan's `_nixos_activate` has neither (`update.py:495-566`).

No secret is uploaded. sops-nix decrypts on the target, because the
encrypted file is placed in the store by `builtins.path`, as the
`sopsFile` attribute (clan-core,
`nixosModules/clanCore/vars/secret/sops/generators-to-sops.nix:63`), so
the ciphertext travels inside the closure. The only thing a deployment
could need to upload is the machine's own age private key, and that
persists in `/var/lib/sops-nix` from the installation; `clan vars upload`
writes it as `key.txt`, in `SecretStore.populate_dir`
(`clan_lib/vars/secret_modules/sops.py:243-260`),
so a machine whose age key is rotated is given the new one by an
administrator running `clan vars upload <machine>` before its next
deployment. The `activation` and `partitioning` branches of
`populate_dir` decrypt real values (`sops.py:262`, `:281`), and only
`clan machines update` delivers them. The vars gate reports a deployable
machine with a generator that needs either as a problem (§11;
`OUT_OF_BAND_PHASES` in
`library/python/buildbot/vars-gate/clan_destiny/buildbot/vars_gate/gate.py`),
so its pipeline ends WARNINGS and its deployment is skipped: such a
generator is caught rather than deployed without its secret, and the build
stays green.

## 12.6 Machines that are offline

This subsection specifies what a deployment does when its target is off,
behind, or deployed to twice.

Invariants: L-1, L-2, L-6, L-8 (§18).

A build request for a builder whose only worker is absent **queues for
ever**. `BasicBuildChooser._popNextWorker` returns `None` and
`BasicBuildChooser.popNextBuild` breaks before claiming anything
(`buildbot/process/buildrequestdistributor.py:240-242`), and
`BuildRequestDistributor._maybeStartBuildsOnBuilder` stops on that
(`:518-524`), so the row stays `complete=0` and unclaimed.
`JanitorConfigurator` never touches build requests
(`buildbot/configurators/janitor.py:78-99`), and buildbot has no
`unclaimExpiredRequests`.

`Builder.canStartBuild` is not a skip lever: a worker it refuses is
recycled to the head of the pool by `BasicBuildChooser.popNextBuild`
(`buildrequestdistributor.py:248-260`) and the database row is left
untouched. A build can only finish SKIPPED through
`BuilderConfig(do_build_if=...)` (`buildbot/config/builder.py:62`,
`:182-185`), which `Build.startBuild` evaluates
(`buildbot/process/build.py:379`, the SKIPPED result at `:417-429`) after
a worker has been claimed, so it is useless for an absent machine.

The rule that follows is: **no builder has a worker that can be absent
with nothing to end the wait**, and no builder runs on a deploy target as
such. Two cases follow from that
(`codebases/clan_destiny/builders.py`, `initialize`).

The builders of §9.3 that run on the latent worker never queue
indefinitely, because a worker that cannot be substantiated raises
`LatentWorkerCannotSubstantiate` and the build ends as EXCEPTION (§5.1).

The deploy builders, `deploy-<machine>`, run on the master-local worker,
which is always present, so the build does start. A target that is
unreachable is detected
inside that build: the probe step, `DeployProbe`, step name
`clan-deploy-probe` (`codebases/clan_destiny/steps/clan.py`), sends
`{"v":1,"op":"ping"}` with a short
connect timeout, and the activation is skipped when the target does not
answer. Nothing is left queued, because the build ran. The probe step's
`maxTime` is `deploy.probeMaxTimeSec` in the codebase settings, 120
seconds by default, which ends a session that connected and then hung.
It must exceed ssh's connect timeout, `CONNECT_TIMEOUT_SEC` in
`constants/ssh.py`, ten seconds, so that a target that does not answer
is reported by ssh as offline before the step is killed, and the
settings refuse a value of ten or less.

Only a target that cannot be reached is offline. ssh exits 255 both
when it never reached the target's sshd and when sshd refused it, for a
key the target no longer authorises or a host key that no longer
matches. The probe reads standard error to tell them apart
(`_UNREACHABLE`): a line "ssh: connect to host `<host>` port `<port>`:"
with "Connection timed out", "Connection refused", "No route to host",
"Network is unreachable" or "Host is down", or a line "ssh: Could not
resolve hostname", makes the probe SKIPPED, "offline, skipped", and the
activation skips after it;
anything else is a FAILURE. So is a reply that is not a `PingResult`, or
one that names another machine. A refusal is a fault somebody has to fix
(a deploy key rotated on one side only is the usual one, §12.8),
and reading it as "offline" would leave the machine behind with a row that
looks deliberate. An error that ssh prints after the TCP connection, such
as "Connection closed by `<address>`", is not in the list either: sshd
drops the connections of a source address after refused authentications
(`PerSourcePenalties`, enabled by default in OpenSSH 10.5p1), so a refused
key gives first a refused key error and then dropped connections, and
both are failures.

The probe records its result in the property `clan_online`. The
activation step, `Deploy`, step name `clan-deploy`, runs only when
`clan_online` and `clan_gate_ok` are both true, and each defaults to
false, so the step does not deploy without an answer or without a vars
verdict.

The deployment builder of the machine of the master has one more step
after the activation, which evaluates the run again when the master host
has a new generation (§12.12).

**Deployments of one machine run one at a time, and the newest wins.**
Each deploy builder holds a master lock named `deploy-<machine>` for the
whole build (`factories/deploy.py`, `machine_lock`), so two deployments of
one machine queue rather than race,
and deployments of different machines still run side by side. Queued
builds start in the order they were queued, which is not always the
order their closures were built: a deployment of an old closure can be
waiting on a slow target while a newer pipeline build completes. So the
activation step first looks for a newer `build-<machine>`
build of the same branch than the one this deployment came from, which
the trigger records in `clan_source_build`. The lookup reads the last 50
finished builds of that builder, and takes the newest build of the branch
whose result is SUCCESS or WARNINGS and which has an output path. When
that build is newer and
holds a different closure, or one it did not sign, this deployment is
SKIPPED, "superseded by #`<n>`", with a `superseded` log, and that
build's own deployment, queued
behind this one, applies the newest closure. A newer build of the same
closure does not supersede it, and neither does a build still running, or
a newer build that did not succeed:
this deployment is fired by its own pipeline build before that build
completes. A deployment that does not say which build it came from
fails, because guessing either way is wrong somewhere.

The lock orders what the master starts. What it does not start (an
administrator's request by hand, or a switch still running after the
master timed out on its session), the agent waits for, for a bounded time,
before it refuses (§12.5). A refusal after that wait is a FAILURE of the
deploy step, which a later deployment of the machine retries.

That is the ordinary case, and catching up afterwards is what the
owner's deployment button is for (§4.5.1). A forced deployment is not
handed the closure to activate, and both conditions on the activation
step are false on a missing property, so it would skip its own
activation and report success having deployed nothing. The factory's
first step, `ResolveDeployInputs`, step name `clan-deploy-inputs`,
therefore **resolves its own inputs**. It runs only when the build has no
`nix_out_path` property. The test is on the property and not on the
scheduler, so a trigger that does not set the property also gets the
step. The step is hidden when it skips.

It resolves them from the master's own database: the newest
**successful** `build-<machine>` build, among the last 50 finished builds
of that builder, one whose result is SUCCESS or
WARNINGS, whose `branch` property equals this build's, and which has an
output path. The step copies the output
path (`nix_out_path`), the vars verdict (`clan_gate_ok`,
`clan_gate_report`), the commit (`nix_commit`) and the evaluating
generation (`master_evaluating_generation`, §9.6) that build recorded,
and sets its number as
`clan_source_build`, which is what the superseded check compares
against. A value that the build did not record is not set. A newer
build of that branch that ended in any other state, or is still
running, is not a candidate. When newer builds of the branch
finished in another state, the step still resolves the older successful
build, and the deployment ends WARNINGS, naming those newer builds in the
step summary and in a `passed-over` log: the
machine receives the last closure that built, and the row says that it
is not the branch's newest commit. A build with stale vars also resolves
with WARNINGS, and the activation step then skips.

Three properties have to be there, not two. A successful
`build-<machine>` does not imply a signed closure: a machine the pushed
reference's signing policy does not cover stops cleanly after its build
(§9.1), so the sign, copy and root steps all skip and the build still
ends green carrying the output path and the verdict. The step reads the
third property, `nix_signed_by`. A build without it is
therefore refused here and not looked past: the signature is what says
the closure was copied to the zone cache and rooted there, so without it
there is nothing on the receiver to realise.

The refusal is exact rather than approximate, and walking back to an
older signed build would be the approximation. The branch selects the
policy and coverage is a lookup in one generated table, so signedness is
uniform across every candidate of a fixed branch and machine: an older
candidate differs in nothing. The one case where it differs is a policy
table that has changed since, and there walking back is wrong: a
machine removed from that policy would yield a closure the current table
no longer authorises, which the target still honours until it is
redeployed (§16.10). So the failure names the machine, the branch, the
policy that branch selects and the two remedies (`_unsigned_reason`):
deploy from a reference whose signing policy covers the machine, or ask an
administrator to deploy from the shared branch.

Only the newest `generationsKept` roots per machine survive (§10.5), so
a path this step names may have been collected since; the agent realises
from the zone cache and fails when it cannot, as any deployment left
waiting too long does.

The verdict travels rather than being recomputed, and that is exact
rather than approximate: the gate reads the flake source at the
evaluated commit (§11.3), so its answer is a function of the commit and
the machine, both of which the closure fixes. Re-running it here is not
an option either: the gate runs inside the evaluator, on the build host,
and this builder does not.

Neither is asking the evaluator or the signer. The evaluator's socket
and the key that reaches the signer are both on the build host, and
this builder is on the master-local worker precisely because the key
that may activate a system is not there (§12.8). The
receiver's newest garbage collection root would give a path and no
verdict, and reading it would need another operation on the agent and
a grant for it on the master's key (§12.3).

Nothing is trusted by any of this. The properties are the master's own,
the master is not an enforcement point (§3.6), and the agent verifies
the signature and re-derives its own policy whatever the request says
(§12.4).

No match is a **failure** naming the branch, the builder and the machine,
and the remedy: force the evaluation of that reference first. An
owner then reads what to force first rather than a green row. The step
writes that reason to a log of its own, `resolve`, before raising, because
the message of a `BuildStepFailed` is discarded by the handler
(`buildbot/process/buildstep.py:578-579`) and this step has no command
log to leave it in. It halts the build (§9.5): the two steps after it
are a reachability probe and an activation, and there is nothing left
to probe for or to activate.

## 12.7 The `register-root` verb

This subsection specifies what a receiver pins, for which machine, and how
many.

Invariants: I-10, L-1 (§18).

The same agent, on a receiver, accepts

    {"v":1,"op":"register-root","machine":"nsrv-sfo-quark",
     "toplevel":"/nix/store/...-nixos-system-nsrv-sfo-quark-25.11",
     "request_id":"buildbot/4711/nix-register-root-nsrv-sfo-quark"}

and performs steps 2 to 5 of §12.4 against the **named** machine rather
than against itself (`provenance.py`, `verify_for_machine`). It then roots
the closure at
`/nix/var/nix/gcroots/clan-destiny/<machine>/<generation>` and prunes that
directory to `generationsKept` entries, as root (`gcroots.py`,
`register`). On a receiver, a `systemd.tmpfiles` rule creates
`/nix/var/nix/gcroots/clan-destiny` with mode 0755, owned by root. The
agent creates the directory of a machine on demand.

The step that sends it, `RegisterRoot`, step name `nix-register-root`
(`codebases/clan_destiny/steps/nix/distribute.py`), has a `maxTime` of
`deploy.registerRootMaxTimeSec` in the codebase settings, 300 seconds by
default. The verb verifies signatures and writes a link, which takes
seconds, so the deadline ends a session that hangs rather than holding
the pipeline and the build host's sleep lock (§6.4). Like the probe's
(§12.6), it must exceed ssh's connect timeout of ten seconds, and the
settings refuse a value of ten or less. The step has `haltOnFailure`: a
receiver can collect an unrooted closure before the deployment gets it,
so the build stops before the trigger. The step fails when the reply is
not a `RegisterRootResult`, and its summary is "pinned `<machine>` as
`<root>`".

Step 4 resolves its key set from the named machine, and not from this
host. A root answers a different question from an activation: not
whether the closure may run here, but whether it may be stored here for a
machine this host serves, and the policies that answer that are that
machine's. A receiver that is a shared machine accepts the
`admin` policy alone; answering with its own set would refuse every
closure a machine
owner signed for a machine of this zone, and the closure would be left
valid and unrooted for a collection to take, with the copy step
reporting success. Step 5 reads the fleet-wide integrity set, as it does
everywhere (§12.4).

Per machine, and not per zone. A union over the zone would root a closure
for a machine whose owner did not sign it, which is wider than the
activation decision the root exists to serve. The named machine must be
in the receiver's own zone machine table (`zoneMachines`), which comes
from its
configuration and not from the request, and that table is what carries
the key set: membership and key set are one lookup because they are one
question (`accepted_keys_for`). A machine outside the table is refused
with "`<machine>` is not a machine of this host's zone".

Widening the receiver's own accepted set instead is not an alternative.
That set is what step 4 of §12.4 reads for an **activation** on the
receiver, so listing every owner's policy there would let any of them
deploy a system onto the receiver itself.

A receiver therefore accepts a `register-root` for any machine in its
zone, and a `deploy` only for itself, and the two arrive on different keys
(§12.3).

**The root is made by nix, not by `symlink`.** The agent runs
`nix-store --option substituters "" --realise --add-root <link>
<toplevel>` as root (`add_root`). nix registers a temporary root before it
writes the
link, and a collection already in progress honours that through its
socket, where a bare symlink written after the collector enumerated its
roots pins nothing until the next run. With no substituter, a closure
collected since it was verified fails here rather than being fetched
again. The scan, the link and the pruning hold an exclusive file lock on
the machine's
directory itself, so two pipelines registering one machine at once
allocate two slots and not one twice, and the lock adds no file to the
directory.

`<generation>` counts distinct closures, not calls: registering a closure
that already has the newest root changes nothing, and registering one
that has an older root moves it to a new newest slot and drops the old
one, in that order, so a root always pins the closure. A closure copied
again (a revert is the usual case) is the closure
most recently wanted, and leaving it in its old slot would make it the
next one pruned. The first slot of a machine is 1.

This is strictly better than letting the copy step create the root: the
number of roots is bounded by the side that owns the policy, the pruning
happens as root, and nothing can be pinned that the builder did not sign
(§10.5).

## 12.8 The ssh keys

This subsection specifies which ssh keys reach which forced command, and how
they rotate. §19 lists every credential of the clan in one table.

Invariants: I-11 (§18).

The generator names are in `library/nix/ci/generators.nix` of
clan-destiny. Each generator is `mkKeyGenerator <owner>` of
`library/nix/nixosModules/ci/deploy-keys.nix`: a shared clan vars
generator that makes one ed25519 keypair with no comment, with a public
file `publicKey` and a secret file `privateKey`, mode 0400, owned by
`<owner>`.

| Keypair | Generator | Private half | Public half | Rotation |
|---|---|---|---|---|
| master deploy key | `clan-destiny-deploy-activate-key`, declared by `buildbot-master.nix` | the master host, readable by `buildbot-master` only | every target's root `authorized_keys`, with `--allow ping --allow deploy` | regenerate the var, then `clan machines update` every target and the holder |
| builder deploy key | `clan-destiny-deploy-register-root-key`, declared by `buildbot-worker.nix` | the build host, readable by `buildbot-worker` only | each receiver's root `authorized_keys`, with `--allow ping --allow register-root --allow add-signatures` | regenerate the var, then `clan machines update` each receiver and the holder |
| signer caller key | `clan-destiny-signer-sign-request-key`, declared by `buildbot-worker.nix` | the build host, readable by `buildbot-worker` only | `clan-signer`'s `authorized_keys` on the signer host, with the signer as its forced command (§7.6) | regenerate the var, then `clan machines update` both hosts (§20) |
| signer store key | `clan-destiny-signer-build-host-key`, declared by `clan-signer.nix` | the signer host, readable by `clan-signer` only | `clan-signer-store`'s `authorized_keys` on the build host, with `clan-destiny-signer-store` as its forced command (§7.7) | regenerate the var, then `clan machines update` both hosts (§20) |
| target host keys | `clan.core.vars.generators.openssh`, files `ssh.id_ed25519{,.pub}` | each target | `clan-destiny.typed-tags.knownHosts.<host>.sshPubKey` (`library/nix/nixosModules/typed-tags.nix`) | per clan vars |

There are four keypairs: two for the deploy agent, and two
between the build host and the signer, one per direction. Each private
half is declared only by the module of the host that holds it, so a
shared generator never carries it anywhere else (§15.8). One generator
for the two deploy keys would put the private half of the master on the
build host. A module that needs a public half reads it with `publicKeyOf`
of `deploy-keys.nix`, through `clanLib.getPublicValue`: a public shared
var is in the repository in clear text, so every machine can read it, also
when only the holder of the private half declares the generator. A public
half that is not generated fails the evaluation with the remedy, `clan
vars generate` and a commit of the result.

Host key verification uses what exists:
every entry of `clan-destiny.typed-tags.knownHosts` has `hostKeyCheck =
"STRICT"` by default, and each caller's `known_hosts` is generated from
that attribute
set, so a man-in-the-middle on the tailnet is detected. destiny-config
provides the entries of that table. The agent needs no
key of its own; it sits behind the host key. The name that ssh dials for
a machine is `knownHosts.<machine>.endPoint`. The master module asserts
that each machine of the ownership table and each receiver has an
`endPoint`, and that the `endPoint` is one of the `hostNames` of the same
entry, because a dialled name that is not there fails each deployment
with a host key error. The `known_hosts` files are the options
`clan-destiny.ci.buildbot-master.ssh.masterKnownHostsPath`, on the master
host, and `ssh.workerKnownHostsPath`, on the build host; both default to
`/etc/ssh/ssh_known_hosts`.

Every ssh invocation names what it uses and refuses to improvise:
`-F none`, `-i <key>`, `IdentitiesOnly=yes`, `StrictHostKeyChecking=yes`,
`UserKnownHostsFile=<generated>`, `GlobalKnownHostsFile=/dev/null`,
`BatchMode=yes` and a connect timeout,
by default `CONNECT_TIMEOUT_SEC` of `constants/ssh.py`, ten seconds.
Without `-F none` ssh would read the user and the system configuration
files (ssh(1), OpenSSH 10.6p1), where a `Host` block can
set `HostName`, `Port`, `User`, `ProxyCommand` or `HostKeyAlias`, which
no option above overrides; without `IdentitiesOnly` it would offer
whatever else an ssh agent or the account's `.ssh` directory holds;
without the explicit
`UserKnownHostsFile` the strict setting would check against a file
nobody generated; `GlobalKnownHostsFile=/dev/null` makes the named file
the only file that ssh reads host keys from (§7.7); `BatchMode` makes a
refused key fail the command, and not wait at a prompt. The master's
`ssh_command` (`steps/utils.py`) and the agent's `ssh_command`
(`reconcile.py`, for `reconcile-signatures`, §12.11) build these options
each, because the agent does not depend on
the master (§13.1); the agent has its own constant,
`SSH_CONNECT_TIMEOUT_SEC`, ten seconds. The agent's command adds
`Compression=yes`: its
request is about 1 MB for a closure of 3783 paths, and zlib at level 6
makes it 61% of that. The request carries only
store paths and signatures, which are public, so a compression oracle
has no secret to recover.

**The ssh keys are rotated by hand, not by this pipeline.** Each is one
keypair of one generator, and each `authorized_keys` line names
that one key. Once the var is regenerated, the holder's next activation
installs a private half that no target accepts until that target is
itself deployed, and the deployment that would carry the new public half
to a target is the one the new key can no longer make. So the rotation
is a `clan machines update` of every machine that holds either half
(every target for the master's key, each receiver for the builder's,
both hosts for the signer's two keys), run by an administrator, with the
holder last. The signer's keys follow the same argument: once one end
has the new half and the other does not, no signature can be made, so
the pipeline cannot deploy the other end. A target the rotation missed
answers the probe with a refused key, which §12.6 reports as a failure
and not as a machine that is off.

## 12.9 Why `authorized_keys` and not the OpenBao certificate authority

This subsection specifies how the agent's keys are authorised: by
`authorized_keys` lines, not by certificates.

The OpenBao ssh secret engine is already used for backups, where it issues
short-lived user certificates with a `force-command` critical option,
`allowed_critical_options = "none"`, `allowed_extensions = ""` and
`allowed_users = "root"` (destiny-core,
`library/python/toolbelt/toolbelt/commands/backups.py`), and the
target side is two settings of sshd: `TrustedUserCAKeys` and
`ExposeAuthInfo = true` (clan-destiny,
`library/nix/nixosModules/backups.nix`).

That authority buys three things here: a short time to live, central
revocation without touching every machine, and a per-request audit record
through `key_id`. It costs an availability dependency on OpenBao at
exactly the moment a deployment is most needed, a shared AppRole whose
compromise mints root-principal certificates fleet-wide, and a
certificate authority private key to keep.

`authorized_keys` is chosen. The forced command is emitted by one NixOS
module for every machine, so the "a machine cannot forget the restriction"
property is already centralised and does not need the certificate. Central
revocation matters less than it does for backups, because the key's holder
is a host under our control rather than a person who can leave, and
because the agent's policy rather than the key is what bounds the damage.
Revoking an ssh key is the same operation as rotating it: regenerate its
var and run `clan machines update` on the holder and on every machine
that lists the public half (§12.8, §20.6).

In addition, the caller's identity is useless as a policy input here.
There are two callers, each with one power, and this design assumes both
are the adversary. A certificate authority exists to attest caller
identity, so it would be paying for the one thing §3.6 cannot use. What
separates the two powers is which key opens which forced command, and that
needs no authority.

## 12.10 Policy keys on the targets

This subsection specifies how a policy-key rotation is confirmed on the
targets and the receivers, and how a revocation is purged from their
stores. The order of the operator's steps is in §20.

Invariants: I-9 (§18).

A policy key reaches a target as configuration: the target accepts the
`live` versions of its policies (§12.4 step 4) and trusts every `live` and
`retired` version of every policy for integrity (step 5), and it learns
both from its own closure. The versions and their states are in
`policyKeyVersions` of `library/nix/ci/ownership.nix`; a policy that is
not there has one `live` version, 1. The name of a key is
`clan-<policy>-<version>` (`keyNameOf`), for example `clan-admin-1`. A
rotation or a revocation is therefore a
deployment, and the two things it needs from the targets are a way to
know every target has taken it, and, for a revocation, a way to remove
what the revoked key alone vouched for.

### Confirming a rotation

A rotation retires its outgoing version only
once every target that accepts the policy accepts the incoming one
(§7.9). A target that was off, or whose deployment was skipped, when the
new set was deployed still accepts the old set alone, and retiring the
old key then leaves it accepting nothing a new closure carries. A
receiver lags the same way for the machines it roots for: its zone table
(§12.7) is its own configuration too, and a receiver that still holds the
old set for a machine refuses to root that machine's closures once they
carry only the incoming key, leaving them unrooted in the zone cache. The
agent's `ping` reply names the live keys the machine accepts and, on a
receiver, the keys each machine of its zone is rooted under (§12.3), and

    clan-destiny-buildbot-master check-agents --settings <the rendered file>

run on the master host, the one host that holds the master's deploy
key, pings every built machine's agent with that key
(`commands/check_agents.py`). `--settings` defaults to the environment
variable `CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS`. The command prints one
line for each machine, `<machine>: ok` or `<machine>: <problems>`. The
problems are:

- the machine did not answer, with the last line of the error of ssh or
  of the agent;
- the reply is not a `ping` reply, or names another machine;
- the reply lacks a live key of a policy that covers the machine ("does
  not accept `<keys>`");
- on a receiver, the zone table lacks such a key for a machine it roots
  for ("roots `<machine>` without `<keys>`"), or lacks the machine ("does
  not root for `<machine>`");
- the agent is too old to report its keys or its zone table ("deploy a
  newer agent").

A zone receiver that is not a built
machine is listed too, since its table cannot be asked for. The command
exits 1 when any machine has a problem, so the retiring step is gated on
it. It
changes nothing anywhere. An extra key is not a problem: a retired key a
machine still lists is the next deployment's to drop.

### Purging a revocation

A version marked `revoked` leaves the
policy-key table, the integrity set and `trusted-public-keys` of every
machine that activates the change (§7.10). Paths that only it vouched for
are still valid in the stores that already hold them, and a store does
not re-check a valid path, so on each receiver and on each target an
administrator removes them:

1. list the paths that verify only under the revoked key, by running

       nix store verify --all --sigs-needed 1 --no-contents \
         --option secret-key-files "" \
         --option trusted-public-keys "<keys>"

   twice: once with every other integrity key, and once with the revoked
   key alone. A path the first run names and the second does not is one
   the revoked key vouches for and no other key does. A path some other
   key also signed, or that `cache.nixos.org-1` signed, is named by
   neither or by the second only, and stays;
2. on a receiver, remove every root under
   `/nix/var/nix/gcroots/clan-destiny/` that names a listed path or a
   closure containing one. On a target, first activate a closure that
   contains none of them, then remove the older system profile
   generations that do, with `nix-env -p /nix/var/nix/profiles/system
   --delete-generations <numbers>`;
3. `nix-store --delete` the listed paths, which refuses a path that is
   still referenced or rooted, so a refusal names what step 2 missed.

The next sign re-signs the closures that are still built on the build
host, and the next copy transfers the deleted paths again under the
current keys. A closure whose toplevel only the revoked key signed can
no longer be activated, which is the point of revoking it.

## 12.11 The `add-signatures` verb

This subsection specifies how a receiver's copy of a path gets the
signatures that the build host's copy carries, when the copy did not
transfer the path.

Invariants: I-9, I-20, L-1, L-13 (§18).

A copy does not transfer a path that the receiver already holds (§10.2).
When the receiver's copy carries no signature by a key of the integrity
set, the integrity check of §12.4 step 5 refuses each closure that
contains the path: at the root registration of §12.7, and at the
deployment of each machine of the zone that holds its own unsigned copy,
because the zone cache serves the receiver's copy. A receiver holds such
copies when it built a path itself, or when a deployment by hand (§20.1)
copied it there without a signature. A system shares many paths with the
systems of other machines: units, `etc` files, password hashes. The copy
cannot repair it. The gRPC daemon adds signatures only to the paths that
it publishes to niks3 (`Cache::publish`, nix-grpc-store,
`src/daemon/cache.hh:107-114`), and no request of its protocol adds a
signature to a path that a client names.

The build host's copy carries the signature. The signer signs the whole
closure, with `nix store sign --recursive`, with each live key of the
selected policy, in the build host's store (§7.4,
`library/python/buildbot/signer/clan_destiny/buildbot/signer/sign.py`,
`_sign_with`), and each of those
keys is in the integrity set. The verb carries that signature to the
receiver's copy. A closure that the signer never signed, such as one
built and deployed by hand, has no signature to carry. In one measurement
of such a closure, of a receiver, the build host held all 552 unsigned
input-addressed paths of the receiver's copy, and each of the build
host's copies was unsigned as well.

### The request

On a receiver, the agent accepts

    {"v":1,"op":"add-signatures","machine":"nsrv-sfo-quark",
     "toplevel":"/nix/store/...-nixos-system-nsrv-sfo-quark-25.11",
     "signatures":{"/nix/store/...-unit-sshd.service":["clan-admin-1:..."]},
     "request_id":"buildbot/4711/nix-add-signatures-nsrv-sfo-quark"}

on the builder's key, beside `register-root`. Only a receiver's forced
command allows it (§12.3). `signatures` has an entry for each
input-addressed path of the closure whose build host copy carries a
signature by a key name of the integrity set, with those signatures. The
receiver compares them with its own copies (below).

The agent does these checks, in this order, and does all of them for each
request (`dispatch.py`, `_add_signatures`; `signatures.py`):

1. **The machine and the toplevel.** `machine` is in the receiver's zone
   machine table, the lookup that `register-root` makes first (§12.7).
   The name of `toplevel` is a system closure of `machine`, which is the
   name half of §12.4 step 2. The `etc/hostname` half does not run: it
   opens a file inside the closure, and the verb checks no policy
   signature before it (§12.4). `toplevel` is valid in this store and
   input addressed (§12.4 step 3); the agent learns both from the read of
   step 2. A request that fails one is refused
   whole.
2. **The closure, as this store holds it.** The agent reads the closure
   of `toplevel` and the path information of each of its paths with one
   command, `nix path-info --json-format 1 --json --recursive <toplevel>`,
   in its local store (`read_closure`). A copy needs a signature when it
   is input
   addressed and no signature that it carries passes the check of step 3.
   A content-addressed path needs none (`CmdVerify::run`,
   `src/nix/verify.cc:139-140`). The agent ignores the entry of a copy
   that needs no signature, and refuses each signature of an entry whose
   path is outside
   the closure, with the reason "the path is not in the closure".
3. **Each signature.** For each entry of a copy that needs a signature,
   the agent accepts a signature when its key name is in the integrity
   set, and when it verifies with that key over the fingerprint of this
   store's copy (`check`, `PathInfo.fingerprint`):
   `1;<path>;<NAR hash, sha256 in nix32>;<NAR size>;<references, sorted, comma-separated>`
   (`ValidPathInfo::fingerprint`, nix `src/libstore/path-info.cc:49-55`).
   `nix path-info --json` gives the NAR hash in its SRI form,
   `sha256-<base64>`, and the agent converts it to `sha256:<nix32>`. The
   agent verifies the Ed25519 signature itself, with the `cryptography`
   package. A signature that does not verify is refused with its path, its
   key name and the reason: the key name is not a key of the integrity
   set; the signature or the key is not valid base64, or has not the
   length of Ed25519; or "the signature does not verify over this store's
   copy of the path: its NAR hash, NAR size or references differ".
4. **The addition.** The agent writes one narinfo for each path that has
   an accepted signature, with this store's NAR hash, NAR size and
   references and the accepted signatures, into a binary cache in a
   temporary directory (`write_cache`). It then runs, as root,
   `nix store copy-sigs --substituter file://<directory> --stdin`, with
   the paths on standard input (`add`). When the copies already carry
   each accepted signature, the agent does not run the command.

The agent verifies each signature itself, because nothing else does
before the signature is in the store. `copy-sigs` compares the NAR hash,
the NAR size and the references of the two copies (`CmdCopySigs::run`,
nix `src/nix/sigs.cc:70-72`), and then adds each signature of the source
without checking it (`:74-76`), and nix has no command that adds a
signature given as a string. A signature that does not verify does not
count in step 5 of §12.4. The agent refuses it so that the narinfos of a
receiver, which harmonia serves to its zone, carry only signatures that
verify.

### What the verb does not change

The verb makes no path acceptable that was not acceptable before. The
integrity check counts a signature only when it verifies with a key of
the integrity set over the path's NAR hash, and the verb adds only such
signatures. It changes which copy carries a signature, not what a
signature proves.

The verb does not touch the policy binding. Step 4 of §12.4, and of
§12.7, reads the toplevel against the accepted keys of the machine, as
before. A caller can add a signature by an accepted key to a toplevel
only when the signer made that signature.

The caller is the build host, which a compromised master reaches
(§16.3). What it can send is a signature that exists. Each one was made
by the signer over the build host's bytes, so the receiver can vouch
only for bytes that an integrity key signed, which is the bound of
§16.31.

### The size of a request

One request carries every entry, and its bound is 4 MiB, the bound of
every operation (§12.3). An entry is about 260 bytes: the closure of a
cache host made 1388 entries and
337,350 bytes, and the closure of the build host 3731 entries and
986,922 bytes. With the two signatures of a rotation (§7.9) an entry is
about 100 bytes longer, about 1.36 MB for the second closure. The bound
holds about 15,000 entries. The agent reads one line of at most 4 MiB
and refuses a longer one unparsed.

The bound is one constant, `MAX_REQUEST_BYTES` in `protocol.py`, which
both ends read, and not a setting of the policy file. With two policy
files that disagree, a request between the two values would be a
refusal of the receiver, and not a `request-too-long` report that names
the repair. A change of the constant is a protocol change (§20.2).

The request goes from the build host to the receiver over ssh, and never
through the master. buildbot sends the standard input of a remote command
inside its one `startCommand` call (buildbot,
`master/buildbot/worker/protocols/pb.py:252-253`), and banana refuses a
string longer than 640 KiB (`SIZE_LIMIT`, twisted
`src/twisted/spread/banana.py:94`, `:363-366`). That is why the build host
makes the request (below), and not the step on the master.

### The reply

    clan-destiny-deploy: {"machine":"nsrv-sfo-quark","op":"add-signatures",
     "added":46,"refused":[],"unsigned":[]}

`added` is the number of accepted signatures that the copies of this
store did not have. `refused` is a
list of `{path, key_name, reason}`, one for each signature that the agent
refused
in steps 2 and 3. `unsigned` lists the paths of the closure whose copy
needs a signature and that the request has no entry for: no request can
add a signature to them. A path whose entry the agent refused is in
`refused`, not in `unsigned`. A refused signature does not fail the
request. A
request that the agent refuses whole, in step 1, or because the read of
the closure or `copy-sigs`
failed, fails with the error on standard error (§12.3).

### The command on the build host

`clan-destiny-deploy-agent reconcile-signatures` makes and sends the
request (`commands/reconcile_signatures.py`, `reconcile.py`). Its options
are `--machine`, `--toplevel`, `--receiver` (the ssh name of the
receiver), `--identity`, `--known-hosts` and `--request-id`, all required.
It runs on the build host, as `buildbot-worker`, from the agent
that the build host has because it is a deploy target (§3.1):

1. It reads the build host's closure, with
   `nix path-info --json-format 1 --json --recursive <toplevel>` in the
   local store.
2. It makes an entry for each input-addressed path, with the build
   host's signatures by key names of the integrity set
   (`request_entries`). The integrity
   set is the one of the build host's own policy file (§12.4 step 5),
   which every deployable machine shares and which holds
   `cache.nixos.org-1`. The receiver substitutes the upstream paths
   itself (§10.2), and its copies of them carry that signature only: in
   one measurement, 856 of the 1488 paths of a closure on its receiver
   did. A path whose build host copy has no such signature
   gets no entry.
3. It does not connect when the request is longer than 4 MiB. Else it
   sends
   the request with the builder's key through ssh, as root, with the
   options of
   §12.8. It sends a request with no entry as well, so that the receiver
   names its unsigned copies. It copies the standard error of the session
   to its own.
4. It writes one report line with the sentinel of §12.3,
   `ReconcileSignaturesReport` in `protocol.py`: `machine`, `op`
   (`reconcile-signatures`), `entries`, `added`,
   `refused`, `unsigned`, `request_bytes` and `repair`, which is the
   reason why a repair by hand is the remedy, or null. `added`,
   `refused` and `unsigned` come from the reply, and are zero or empty
   when no request was sent or when the agent refused the operation.

The command reads signature names, and the agent's step 3 is the check: a
name proves nothing (§12.4 step 4).

`repair` is set in two cases (`RepairReason`), and the command then exits
0:

- `request-too-long`: the request is longer than 4 MiB;
- `agent-refused-operation`: the receiver's forced command does not
  allow the operation for the builder's key, and the last error line of
  the agent contains
  "`add-signatures` is not an operation this key may ask for" (§12.3).
  The command recognises that error text only.

Every other failure, a read that fails, an ssh error, another refusal, or
a reply that is not an `AddSignaturesResult`,
exits non-zero with the error on standard error.

The build host's `buildbot-worker` unit has the agent package of that host
on its `PATH`, and `CLAN_DESTINY_DEPLOY_AGENT_CONFIG`, the environment
variable of
`--config` (§12.3), set to that host's policy file
(`clan-destiny.ci.deploy-agent.policyFile`). The worker module
(`library/nix/nixosModules/ci/buildbot-worker.nix`) asserts
that the agent is enabled on the build host. The agent's module also
installs the policy at `/etc/clan-destiny/deploy-agent.json` on every
host that runs the agent, where the command of §20.18 reads the
integrity set by default.

### Why the receiver compares

The build host does not read the receiver's copies. Through a binary
cache, `nix path-info --recursive` asks for one narinfo at a time:
`computeFSClosure` calls `queryPathInfo` for a path and waits for its
path information before it enqueues the references
(`src/libstore/misc.cc:78-79`; `computeClosure`,
`src/libutil/include/nix/util/closure.hh:40-42`; nix 2.34.9), so
`http-connections` does not apply. With `narinfo-cache-positive-ttl` at
0, the in-memory cache of path information holds no entry
(`Store::PathInfoCacheValue::isKnownNow`,
`src/libstore/store-api.cc:372-378`), and `pathInfoToJSON` asks for each
path again, in turn (`src/nix/path-info.cc:48-54`). Each request costs
one round trip. A `grpc://` store does not change this: the walk is the
same, and it asks the store for one path at a time, so the batched
`QueryPathInfos` of §3.3 does not apply.

From the build host to the zone cache of another zone, with
a round trip of 150 to 170 ms, a closure of 1463
paths took 736.9 s to read with the two TTLs at 0, and 247.5 s with an
empty narinfo cache. The read of the same closure in the local store
took 0.42 s. At that rate, a closure of 3783 paths takes about 30 minutes,
which is above the deadline of the step (below).

The receiver reads its own store, which harmonia serves to its zone
(§10.4), so the comparison sees the copies that the integrity check of
each target reads (§12.4 step 5), with no cache between them. Its cost
is the read and the check of each copy's own signatures: for a closure of
3783 paths, the read took 0.83 s and the
check 0.51 s. The cost on the link is one ssh session and one request of
less than 1 MB.

### The step

`AddSignatures`, step name `nix-add-signatures`
(`codebases/clan_destiny/steps/nix/distribute.py`), runs on the build host,
under the sleep lock, after `Copy` and before `RegisterRoot`, under the
same condition, `signed` (§9.4; `factories/machine.py`). Its one remote
command is the command above, with
the receiver's ssh name, the builder's key and its `known_hosts`, and
`buildbot/<build number>/nix-add-signatures-<machine>` as the request
identifier
(§12.3). It has `haltOnFailure`, as `Copy` and `RegisterRoot` have. It
reads the report (`find_report`):

- `repair` set: FAILURE, "repair by hand", with a `repair` log;
- no added signature, no refused signature and no unsigned path:
  SUCCESS, "nothing to repair";
- refused signatures or unsigned paths: WARNINGS, with a `refused` log
  that names each path, key name and reason, and an `unsigned` log that
  names each path. `RegisterRoot` then decides: it fails, naming the
  path, when a path is still without a signature;
- else SUCCESS, "added `<n>` signatures".

With refused signatures or unsigned paths and no added signature, the
description is "nothing added". With unsigned paths, it says how many,
", `<n>` paths unsigned",
after "nothing added" or "added `<n>` signatures", so that it does not
contradict the WARNINGS result.

A command that exits non-zero ends the step FAILURE. So does a command
that writes no report.

The `repair` log gives the reason, and the command of §20.18 with every
argument filled
in, and the host and the account to run it as. The host is the name of
the worker of the build:

    On <worker name>, as an administrator who can ssh as root to
    <receiver ssh name>, run:

      clan-destiny buildbot repair-signatures \
        --receiver <receiver ssh name> \
        --toplevel /nix/store/...-nixos-system-<machine>-...

    then rebuild this build.

`clan-destiny buildbot repair-signatures` is a command of the toolbelt
(destiny-core, `library/python/toolbelt/toolbelt/commands/buildbot.py`).

A refused signature gets no `repair` log, and neither does an unsigned
path. The command cannot repair a copy that differs from the build
host's (below), nor a path that the build host's copy does not vouch for,
and a log that named it would send the operator to the wrong remedy.

The step has a `maxTime` of `deploy.addSignaturesMaxTimeSec` in the
codebase settings, 300 seconds by default. buildbot applies `maxTime` to
each remote command, and the step has one, so the deadline covers the
read on each side and the request. Like `RegisterRoot`'s deadline, it
must exceed ssh's connect timeout of ten seconds, and the settings refuse
a value of ten or less. The read of the build host stays on the build
host, about 3.5 MB of JSON for a closure of 3783 paths, and the step's
log holds the command's standard error and its report.

The five deadlines of `deploy` in the codebase settings (`copyMaxTimeSec`,
`activateMaxTimeSec`, `registerRootMaxTimeSec`, `addSignaturesMaxTimeSec`,
`probeMaxTimeSec`) are options of
`clan-destiny.ci.buildbot-master.deploy`. Each is null by default, and
null keeps the default of the package
(`codebases/clan_destiny/settings.py`, `Deploy`).

### A copy that differs

A receiver that built a path itself can hold bytes that differ from the
build host's, when the build of that path is not reproducible. The NAR
hashes then differ, the signature does not verify over the receiver's
copy, and the agent refuses it in step 3. `copy-sigs` would skip it as
well (`src/nix/sigs.cc:70-72`). The closure stays refused until the
receiver's copy is replaced: §20.19 replaces it, and §16.36 records what
it reaches.

## 12.12 The deployment of the machine of the master

Invariants: L-15 (§18).

The factory adds the step `Reevaluate` (`master/steps/generation.py`,
step name `master-reevaluate`) after `Deploy`, on the deployment builder
of `host.machine` only (`factories/deploy.py`, `initialize`). Its
`doStepIf` is `activated`, which is true when the build has the
property `clan_generation`. `Deploy` sets that property only when the
agent confirms the activation (§12.3). A deployment that skips, that a
newer build supersedes, or that fails, therefore evaluates nothing
again. A force scheduler sets only the properties that it declares, and
none declares `clan_generation` (§4.5.7), so a force request cannot make
the step run.

The step runs in the process of the master, on the master host, so it
reads the file of the installed generation directly, with no command on
the worker. §9.6 gives what it compares, what it triggers and its
results. A FAILURE of the step makes the deployment red after an
activation that succeeded, and the `generation` log says what failed.

The switch of the master host reloads the master while this deployment
runs (§4.1.1). The drain waits for this build, so the step runs during
the drain, and the build ends before the master exits. When a restart
of PostgreSQL stops the master during the switch, the deployment ends in
RETRY, and the master that the switch starts runs it again (§9.6).
