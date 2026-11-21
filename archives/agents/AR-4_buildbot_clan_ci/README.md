<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# Continuous integration for clan-destiny — `AR-4`

A push to clan-destiny evaluates every machine closure, builds it, signs
what the signing policy of the pushed reference covers, copies the result
to the cache host of the zone of each machine, and deploys to every
machine whose vars are current and that is reachable. Evaluation is not
scoped: a push reports every machine it broke, whoever owns it. Signing
and deployment are the gate. A deployment that changes the master drains
it, starts it again on the new configuration, and evaluates again the
run that changed it. The installation runs buildbot 4.4.0a1, a
prerelease, through a nixpkgs overlay; see §2.1 and §15.13.

This specification describes the implementation. It is kept up to date
against the `wip` branches of clan-destiny and destiny-core, and it is
context for work on that implementation.

## Files

The specification is twenty numbered files, one per top-level section;
the file number is the section number. They are authoritative: present
tense, no status, no open questions.

| File | Section |
|---|---|
| `01-scope.md` | what this covers |
| `02-source-references.md` | the revisions of the citations, and the citation format |
| `03-topology.md` | the roles, the flow, and the three trust boundaries |
| `04-buildbot-master.md` | process, sockets, database, web interface, authentication, authorisation |
| `05-workers.md` | the latent worker, the transport, what the worker user needs from nix |
| `06-wake-inhibit-suspend.md` | what the build host needs in order to suspend safely |
| `07-signer.md` | signing policies, keys, and the component that binds a reference to a closure |
| `08-evaluation.md` | the evaluator service, the nix-eval-jobs invocation, the record store, the failure modes |
| `09-build-scheduling.md` | what cache status predicts, why no ordering is needed, the builder set |
| `10-distribution.md` | the copy, the gRPC link, harmonia, garbage collection |
| `11-vars-gate.md` | how staleness is decided, and why a build does not prove it |
| `12-deployment.md` | the deploy agent, its policy, and the key inventory |
| `13-python-libraries.md` | the eight packages, their graph, their boundaries and conventions |
| `14-change-delivery.md` | the gitolite hook, reference ownership, policy selection |
| `15-allocations.md` | what the configuration consists of, and what destiny-config provides |
| `16-accepted-exposures.md` | what this design does not prevent |
| `17-verification.md` | the checks, each with the invariants it tests |
| `18-invariants.md` | the invariants: integrity (`I-n`), liveness (`L-n`), configuration (`K-n`) |
| `19-credentials.md` | every key, certificate and password, in one inventory |
| `20-operations.md` | the runbook, break-glass, protocol skew and onboarding an owner |

## Where the implementation is

| Repository | Paths |
|---|---|
| destiny-core | `library/python/buildbot/{changesource,common,evaluator,master,signer,vars-gate}`, `library/python/deploy-agent`, `library/python/common`, `third_party/buildbot.nix` |
| clan-destiny | `library/nix/ci/`, `library/nix/nixosModules/ci/`, `library/nix/nixosModules/nix-grpc-store.nix`, `library/nix/nixosModules/sleep-inhibitors.nix`, `library/nix/clanServices/ownership/`, `library/nix/inventory.nix`, `library/nix/clan/flake-module.nix` |
| destiny-config | private. It provides the values that §15 lists by name: accounts and groups, ports, DNS records, the tailnet policy, addresses, and the per-machine settings |

## Hosts and private values

This specification names a host only in a role that clan-destiny
`library/nix/ci/ownership.nix` states: the build host and the cache host
of each zone. Every other host is named by its role: the master host, the
signer host, the git server host. Values that destiny-config holds
(identifiers, ports, DNS names, the tailnet policy, hardware addresses,
members) are not in this specification. A section says what
destiny-config provides and which option of clan-destiny reads it.

## How to read

§3 first: the roles, the flow and the trust boundaries. Then §18, which
names each invariant, the component and symbol that enforce it, and the
checks that test it. Then the section of the component at hand. §16 says
what the design does not prevent; read it before you decide that a gap is
an oversight.

Cite a section as `AR-4§7.4`. Citations into other repositories follow
the format of §2.2.

## Traps

Each is recorded in the section that it governs.

| Trap | Section |
|---|---|
| `allowed-users` is `[ "root" ]` on every machine, and the `--option substituters` of an untrusted client is filtered, possibly to nothing, with no message | §5.4 |
| buildbot uses an attached latent worker again without waking it, and its ping before a build has no deadline | §5.1 |
| the authorisation of buildbot allows a request that no rule matches | §4.5.2 |
| an nginx location that declares any `proxy_set_header` inherits none from the server | §4.4.4 |
| `systemd-inhibit` that wraps an `ExecStart` becomes the `MAINPID` of a `Type=notify` unit | §6.3 |
| sshd passes no environment to a forced command, and runs it through the shell of the account, which the default shell of a NixOS system user refuses | §7.6, §12.3 |
| `nix store sign` against a remote store works over `ssh-ng://` and not over `ssh://` | §7.4 |
| `nix copy` does not transfer a path that the receiver holds, so the unsigned copy of a receiver stays unsigned, and no gRPC request adds a signature | §10.2, §12.11 |
| buildbot sends the standard input of a remote command inside one PB call, and banana refuses a string longer than 640 KiB | §12.11 |
| a build request for an absent worker stays in the queue | §12.6 |
| `deploy` is an attribute of a vars file, so a shared generator sends its two halves to every machine that declares it | §15.8 |
| `nix store repair` builds the deriver again when the substitution fails, and reports success | §20.19 |
| `ForceScheduler` is not in `buildbot.plugins.util` | §13.2 |
| `reloadIfChanged` writes no `X-RestartIfChanged=false`, and a switch starts a unit of its reload list that is not active | §4.1.1 |
| buildbot collapses pending requests only when it adds one, and its default rule does not see a property that a step sets | §9.6 |
| buildbot retries no PostgreSQL operation, and a build that loses the database at the end of a step never finishes | §16.38 |

## Follow-ups

Work that this design does not specify and does not depend on:

| Follow-up | Where |
|---|---|
| a suspend policy for the build host. No module implements one; §6.1 is the contract that such a policy must honour | §6.1 |
| no clan vars generator sets `validation`, so the vars gate does not see a change to the script or to an interpolated input of a generator | §11.7, §16.30 |
| a sandbox for each run of the evaluator. It is revisited before a machine owner gets push access | §16.6, §20.3 |
| a staged rollout of a push of the administrator, with a canary machine first | §16.27 |
| generation of the gitolite grants from Nix | §14.2 |
| NixOS VM tests for the security checks of §17 that are done by hand | §17 |
| the move of the buildbot overlay to 4.4.0, and its removal when nixpkgs packages 4.4 or later | §15.13, §20.14 |
