<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 2. Source references

This section states which revision each citation into another repository
is read at, and the form a citation takes.

## 2.1 Pinned revisions

The implementation is in three repositories. They are
`gitolite.kalessin.fr:clan-destiny`, `:destiny-core` and
`:destiny-config`.

| Repository | Visibility | How this specification cites it |
|---|---|---|
| clan-destiny | public, except its `vars/` and `sops/` directories | by path and symbol, in the working tree of the `wip` branch |
| destiny-core | public | by path and symbol, in the working tree of the `wip` branch |
| destiny-config | private | by function only: what it provides, and the clan-destiny option that consumes it. No path, no line, no value |

A citation into clan-destiny or destiny-core names the file and the
symbol: an option, an attribute, a class, a function or a constant. The
symbol finds the place. A line number is not necessary.

A citation into an upstream project is valid at the cited revision
below. The third column gives the version that the `flake.lock` of
clan-destiny and of destiny-core lock, when it is not the cited one.
The line numbers of a citation are those of the cited revision. In the
locked version, the symbol or the quoted text finds the place.

| Project | Cited revision | Locked version |
|---|---|---|
| clan-core | `daf252b0c24b723d3bfe7472877e7ebd74c2a210` (ref `main`) | clan-destiny locks `37cb091c09e073204e4306cf9ff1ca3152927067` |
| nixpkgs | `d3eca1d592fc8b4ff5af5bd5eda94142c79229d6` (26.11, ref `nixos-unstable-lo-patches`) | clan-destiny and destiny-core lock `39846a53696d76fddf906262e4b0540bbb6c06ed`, on the same ref. clan-destiny follows the nixpkgs input of destiny-core |
| buildbot | `v4.4.0a1`, commit `8b6d78e8` | destiny-core, `third_party/buildbot.nix`, builds the tag `v4.4.0a1` with two patches (§15.13) |
| nix | `6d917400` on `master` | the hosts run the `pkgs.nix` of the locked nixpkgs, which is 2.35.6 |
| nix-eval-jobs | `v2.35.4`, commit `9f1553af` | the locked nixpkgs packages 2.35.4, against the nix 2.35 components |
| nix-grpc-store | `v0.2.3`, commit `0d2618a4` | clan-destiny locks `05ff255d93787fedac4688018d0b567a7e322a22`, 59 commits after `v0.2.3` |
| harmonia | `harmonia-v3.3.0-165-g637dd7e`, commit `637dd7e1` | clan-destiny locks `e85cab1d43bf70121f34645a44123e6d61f4a498` |
| twisted | `twisted-26.4.0-596-gbe48511c72` | the locked nixpkgs packages 26.4.0 |
| pydantic | 2.13.4, in the nixpkgs closure | the same |
| unbound | 1.26.1, in the nixpkgs closure | the locked nixpkgs packages 1.26.2 |
| `ngx_http_auth_pam_module` | 1.5.5, nixpkgs `pkgs.nginxModules.pam` | the same |
| buildbot-nix | `1.1.0-358-g3dac4ca08` | not an input. Prior art only; nothing here depends on it |
| netstrings | <https://cr.yp.to/proto/netstrings.txt> | the framing of §13.12 |

The nix citations are to the nix repository at the commit above. The
behaviour that each citation describes is the same on the 2.35 branch,
which the hosts run and which nix-eval-jobs is built against. The
**line numbers** are not: `src/nix/verify.cc` matches the 2.35 branch,
while `daemon.cc`, `local-store.cc`, `path-info.cc`, `remote-store.cc`
and `store-api.cc` move by tens to hundreds of lines between releases.
A citation that does not resolve must be found by its symbol or its
quoted text in the version at hand, not assumed stale.

The remote signing path of §7.4 and §7.7 cites eight more places:
the remote command of `ssh-store.cc`, `RemoteStore::addSignatures`, the
refusal of the base `Store::addSignatures`, `EvalCommand::getEvalStore`,
the `--stdio` branch of `daemon.cc`, `NIX_SSHOPTS` in `ssh.cc`, the shell
splitting of `shellSplitString`, and the body of `nix store sign`. The
same rule applies to them: the behaviour is the same across these
versions, and the line numbers differ.

The buildbot citations are to 4.4.0a1, and nixpkgs packages 4.3.0. The
overlay of §15.13 closes that gap: it makes the cited version the
version that runs, both on the hosts and in the destiny-core package set
that `library/python/buildbot` is built and type checked against. A
buildbot citation therefore describes the deployed code.

The pin is to a prerelease deliberately. Three things that this design
uses exist only in 4.4:

- `IMaybeRenderableType` (`buildbot/interfaces.py:238`), which buildbot
  uses to annotate its own step arguments (`buildbot/steps/cmake.py:46`,
  `buildbot/steps/master.py:60`, `buildbot/steps/shell.py:266`). 4.3.0
  has no such alias and names the bare zope `IRenderable` instead, which
  rejects `Property`, `Interpolate` and `@renderer`: `@implementer`
  registers an interface at run time, and mypy does not see it. Every
  step built with a renderable argument fails to check against 4.3.0;
- `builderNames` typed `IMaybeRenderableType[list[str]]`
  (`buildbot/schedulers/base.py:57`), which allows a renderable builder
  list;
- `self.build` annotated and left populated after a step runs under the
  test harness (`buildbot/test/steps.py:800`). Without it,
  `warn_unreachable` reads everything after the step as dead code (§13).

A return to the 4.3.0 of nixpkgs is therefore not only a version change.
It removes the type checking of §13: the step tests and the
configuration stop checking, and the faults that §13 records as caught
by the checker become faults found at run time. The move of the overlay
to 4.4.0, and its removal when nixpkgs packages 4.4 or later, are
follow-ups; §15.13 says what each move checks again.

## 2.2 Citation format

| Cited | Form | Example |
|---|---|---|
| a section of this specification | `§<n>.<m>`; from outside it, `AR-4§<n>.<m>` | `§7.4` |
| a fact of clan-destiny or destiny-core | the path, then the symbol, each in backticks. A line number is optional | `library/nix/ci/ownership.nix`, `zoneReceivers` |
| a load-bearing fact of an upstream project, on which an invariant of §18, or a security or liveness rule, rests | `` `Symbol` (`path:line`) ``, the symbol in backticks too; inside parentheses, "in `` `Symbol` (`path:line`) ``" | `LocalStore::addSignatures` (`src/libstore/local-store.cc:1642-1657`) |
| a C++ switch case | its function and the case label, each in backticks, then `` (`path:line`) `` | `performOp`, `case WorkerProto::Op::AddSignatures` (`src/libstore/daemon.cc:…`) |
| a Nix fact of an upstream project | the option or attribute path in backticks, then `` (`path:line`) `` | `users.users.<name>.shell` (`nixos/modules/config/users-groups.nix:259-262`) |
| any other upstream fact | `file:line` | `buildbot/worker/latent.py:262` |
| a fact of destiny-config | no citation. The sentence says what destiny-config provides | "destiny-config provides the port of the worker listener, `buildbot.master.pbTLS`" |

The repository is named when the sentence does not make it obvious. A
citation that names none belongs to the repository that the sentence is
about. Every upstream line number is valid at the cited revision of
§2.1. When a line is at a different place in the version at hand, the
symbol or the quoted text finds it.

The symbol is in backticks because a bare one loses any `<…>` it holds
when the Markdown is rendered. One fact has one symbol string: where
several sections cite the same fact, every occurrence spells it the same
way.

## 2.3 Known gaps

| Subject | Gap | Consequence |
|---|---|---|
| destiny-config | the repository is private | a statement about it gives the function of a value and the clan-destiny option that reads it. The reader with access finds the value by that option |
| clan-core, nixpkgs, nix-grpc-store, harmonia, unbound | the locked version is later than the cited revision (§2.1) | the line numbers of a citation are those of the cited revision. The symbol finds the place in the locked version |
| nix | the cited revision is on `master`, and the hosts run a release of the 2.35 branch | the same |
| the suspend policy of the build host | no module of clan-destiny or of destiny-core implements it | §6.1 states the contract. The modules of this specification are correct with a build host that does not suspend |

## 2.4 Specifications referenced by identifier

This specification references no other specification by identifier.
Where it relies on a behaviour that another document defines, it states
that behaviour inline, from the implementation.

A measurement that this specification quotes names the role of the host
it was taken on, when the host is not the one that the sentence
describes.
