<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 1. Scope

This section states what the specification covers, what it leaves out,
and the conditions its accepted exposures rest on.

Specification id: `AR-4`.

This specification describes a buildbot installation. The installation
evaluates, builds, signs, distributes and deploys the clan-destiny machine
closures. It lets the owner of a machine deploy their own branch to their
own machine without an administrator.

It covers:

- the topology, and the trust boundaries between its parts (§3);
- the buildbot master: its process, database, web interface,
  authentication and authorisation (§4);
- the workers and their transport (§5);
- how the build host, `wks-sfo-wintermute`, stays awake while it works,
  and how the master wakes it (§6);
- the signer. The signer resolves a git reference to a commit and signs
  the closure that commit produces, with the key of that reference's
  signing policy. It runs on the signer host, as an sshd forced command,
  and signs in the build host's store (§7);
- the evaluator, which resolves a reference and evaluates it, under a
  uid that holds no key, and runs the vars gate inside the same
  evaluation (§8, §11);
- build scheduling (§9), and distribution to the two cache hosts (§10);
- deployment through a forced-command agent on each machine (§12);
- the eight Python packages that hold the implementation (§13);
- change delivery (§14), allocations (§15), accepted exposures (§16) and
  verification (§17);
- the invariants every component keeps (§18), the inventory of
  credentials (§19), and the operator's procedures (§20).

The implementation is in two public repositories and one private
repository (§2.1):

- destiny-core holds the Python packages, under
  `library/python/buildbot/`, `library/python/deploy-agent/` and
  `library/python/common/`, and the buildbot overlay,
  `third_party/buildbot.nix`;
- clan-destiny holds the NixOS modules, under
  `library/nix/nixosModules/ci/`, the ownership table,
  `library/nix/ci/ownership.nix`, and the `ownership` clan service;
- destiny-config holds the values that are private to the deployment:
  which machine has which role, the accounts and their ids, the ports,
  the DNS names and the tailnet policy. This specification names what
  destiny-config provides by function, and gives no value.

The master and the `buildbot-master` package run and type-check against
buildbot 4.4.0a1, which is a prerelease, through the nixpkgs overlay in
destiny-core, `third_party/buildbot.nix` (§15.13). A return to the
buildbot 4.3.0 of nixpkgs is not only a version change: the type
checking of §13 depends on 4.4 (§2.1). The move to 4.4.0, and the removal
of the overlay when nixpkgs packages 4.4 or later, are follow-ups; §20.14
is the procedure for each.

Out of scope:

- delivering a change to vars or secrets. The administrator delivers
  those with `clan machines update`, then pushes the commit that carries
  them, so that the pipeline deploys closures the machines already run.
  The pipeline deploys a machine only when its vars are present and
  current (§11). It does not tell a vars change from any other change,
  and a vars commit pushed first is deployed in whatever order its
  machines finish (§16.27);
- the gitolite configuration. Its grants are maintained by hand in the
  gitolite administration repository (§14.2). Generating them from Nix
  is a follow-up;
- the policy that suspends the build host when it is idle. §6.1 states
  the contract that such a policy must honour;
- isolating an evaluation from the build host beyond the hardening of
  §8.1. An evaluation that escapes is an accepted exposure (§16.6);
- `aarch64-darwin` and `aarch64-linux` machines (§3.5);
- builds of repositories other than clan-destiny. §13.10 names what a
  second repository would reuse;
- single sign-on. §4.4 states what is done instead, so that a migration
  to an identity provider changes no buildbot configuration.

## 1.1 Conditions

Several exposures of §16 are accepted only while a condition holds. Each
condition has a name, which §16 cites, and the change that ends it.

| Condition | Holds while | Ended by | What is revisited first |
|---|---|---|---|
| **single pusher** | every machine is the administrator's, and only the administrator can push a branch the evaluator evaluates | granting a machine owner push access (§20.3) | the evaluator's per-run sandbox (§16.6), then every entry citing this condition |
| **shared hardware** | the build host and the signer host also run other services, and the remote-builder clients reach the build host's store | builds and signing moving to hardware of their own | §16.5, §16.6, §16.9, §16.24 |
| **hand-kept grants** | gitolite's grants are edited by hand in the gitolite administration repository | generating them from the ownership table | §16.18, §16.26 |
