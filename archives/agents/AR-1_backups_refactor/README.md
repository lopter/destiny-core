<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# `clan-destiny-backups` refactor — implementation specification (v1)

This directory is the authoritative implementation plan for the extensive
rework of the `clan-destiny-backups` Python program, its NixOS module, and the
`clan-destiny` toolbelt described in the 2026-06-13 design conversation. It is
written for an implementing agent that has **not** seen that conversation. It
contains no open questions and no changelog; where the source design left a
choice implicit, this document resolves it and explains why.

## 0. How to read this document

The specification is split into numbered sections. Cross-references use the
section number (e.g. "see §3.4"). Section numbers are stable; treat them as the
canonical anchors.

| File | Section | Contents |
| --- | --- | --- |
| `README.md` | §0 | Scope, trust model, grounding, conventions |
| `01-configuration-schema.md` | §1 | `config.py` model changes |
| `02-job-lifecycle-and-hooks.md` | §2 | `ProcessResult`/`BackupResult`, the `BackupJob` spine, dump/restore, hooks |
| `03-rsync-transport-and-sshd-agent.md` | §3 | `RsyncCommands`, the request marker, and the `sshd-agent` authn/authz/validation protocol |
| `04-cli-ssh-ca-interactive.md` | §4 | CLI command tree, `ssh_ca.Client`, `interactive`/`interactive-issue-cert` |
| `05-nixos-module.md` | §5 | `clan-destiny//library/nix/nixosModules/backups.nix` |
| `06-toolbelt-and-openbao.md` | §6 | `clan-destiny backups init-ca`, `vault rotate-approle`, policy relocation |
| `07-testing.md` | §7 | pytest + `dobles` + the NixOS VM test |
| `08-source-references.md` | §8 | Consolidated source citations (repo + commit + file:line) |
| `skeleton/*.py` | — | Normative Python skeletons referenced by §1–§4 (`config`, `result`, `job`, `rsync`, `auth_info`, `sshd_agent`) |
| `skeleton/nixos-test.nix` | — | Normative NixOS VM test covering the full §3.5 matrix (§7.6) |
| `skeleton/tests/*.py` | — | Normative pytest skeletons referenced by §7 |

The `skeleton/` files are **normative**: they fix module boundaries, class
names, method signatures, and the load-bearing algorithms. Prose in §1–§4
explains intent and edge cases; the skeletons fix the shapes. Where the two
appear to disagree, the skeleton wins for signatures and the prose wins for
behaviour.

## 0.1 Scope

Three deliverables, each in its own repository:

1. **`@destiny-core//library/python/backups`** — the `clan-destiny-backups`
   program (`clan_destiny.backups`). Unify the `dump`/`restore` packages,
   make `BackupJob` the spine of the program, add pre/post hooks, implement the
   real `sshd-agent` server-side API, and pin per-job rsync server invocations
   with `rrsync`-style validation. §1–§4.
2. **`@clan-destiny//library/nix/nixosModules/backups.nix`** — provision the new
   shared clan vars generators, the SSH CA trust on remote hosts, and the
   expanded config JSON. §5.
3. **`@destiny-core//library/python/toolbelt`** — a new `backups` command group
   to provision the OpenBao SSH CA (`init-ca`), plus a generalisation of the
   existing `vault rotate-approle`, plus relocation of the OpenBao policy files
   into `@destiny-core`. §6.

Out of scope (explicitly deferred, do not implement): the future status
database / Rust service / Leptos dashboard mentioned in the design. Do not add
hooks for it.

## 0.2 The trust model (read this before anything else)

Every load-bearing decision in this spec follows from one goal: **a host that
runs a backup job must be able to drive a constrained `rsync` on a peer host,
authenticated and authorised, without any host holding a credential that grants
more than that.**

The mechanism:

- A host that initiates a backup (the **client**, always `local_host` for a
  job — see §0.3) mints a short-lived SSH **user certificate** by calling the
  OpenBao SSH secrets engine mounted at `ssh-backups-ca`, using a single,
  fleet-wide AppRole named `backups`.
- The certificate is signed over the client's **own ed25519 host key**
  (`config.ssh.public_key_path`). The host key therefore doubles as the
  client's authenticated identity.
- The OpenBao role `sshd-agent` **forces** the certificate's `force-command`
  critical option to `/run/current-system/sw/bin/clan-destiny-backups
  sshd-agent` and forbids the caller from overriding it (`allowed_critical_options
  = "none"`; see §6.3 for why this exact value is load-bearing). The role also
  grants **no** extensions (no pty, no forwarding).
- The peer host (the **server**, always `remote_host` for a job) trusts the CA
  via `TrustedUserCAKeys` and sets `ExposeAuthInfo = true`. When the client
  connects, sshd runs the forced `clan-destiny-backups sshd-agent` regardless of
  what the client asked to run; the client's real `rsync --server …` argv is
  exposed in `SSH_ORIGINAL_COMMAND`, and the presented certificate is exposed in
  the `SSH_USER_AUTH` file.
- `sshd-agent` then performs the **real** authorisation in Python: it pins the
  signing CA, maps the client's host key to an fqdn, checks that fqdn owns the
  named job, checks that *this* host is the job's `remote_host`, checks the
  `remote_path` exists and its filesystem is mounted, validates the rsync argv
  against the job
  (`rrsync`-style, default-deny), and only then `exec`s `rsync --server`.

Consequences that the rest of the spec depends on:

- Possessing the `backups` AppRole lets you obtain **only** a certificate that
  runs `clan-destiny-backups sshd-agent` as `root` on a CA-trusting host — and
  that agent re-authorises every request. The AppRole grants no arbitrary
  command execution and no arbitrary path access. **This is why one AppRole can
  be shared by every host** (§6.4): sharing it adds no privilege that a host did
  not already have.
- The cryptographic trust (the cert is validly signed by the CA) is established
  by sshd before `sshd-agent` runs. `sshd-agent` re-pins the *specific* CA and
  performs *application-level* authorisation; it never trusts cert contents for
  anything sshd has not already verified.

## 0.3 Vocabulary

- **Job** — an entry in `config.jobsByName`. Has a `type`
  (`rsync` | `restic-b2`), a `direction` (`push` | `pull`) expressed from the
  point of view of `local_host`, a `local_host`/`local_path`, and (for rsync) a
  `remote_host`/`remote_path`.
- **client** — the host that runs `clan-destiny-backups dump`/`restore` for a
  job; it is always the job's `local_host`, and it is always the SSH client. It
  is the rsync **sender** on a push-dump and a pull-restore, and the rsync
  **receiver** on a pull-dump and a push-restore.
- **server** — the host the client connects to; always the job's `remote_host`,
  always the SSH server, the host that runs `sshd-agent`. The direction × action
  → sender/receiver matrix is given once, normatively, in §3.5.
- **action** — `dump` or `restore`. Modelled as `BackupAction` (§2.3).

## 0.4 Python version

Target **CPython 3.13** as the default interpreter (it is the nixpkgs default;
`pkgs.python3Packages` resolves to 3.13 — the working tree's bytecode caches are
`cpython-313`). Use Python 3.14 (`pkgs.python314Packages`) **only if** a concrete
3.14 feature earns its place; the one sanctioned use is `asyncio.TaskGroup`
eager tasks if and only if §2/§3 introduce concurrent subprocess orchestration
that benefits from it (the current code is sequential and does not). Do not pin
3.14 merely to pin it. `dobles` (§7) has no upstream 3.14 CI; if 3.14 is chosen,
validate its `inspect.signature`-based verification and pytest plugin on 3.14
first, and carry a local patch if needed. `click`, `pydantic`, and `pytest` all
already support 3.14.

Keep the existing strict typing posture: every new function and fixture is fully
annotated, `mypy`/`ty` clean. The repo type-checks under the toolbelt devShell
(do not invent an ad-hoc `nix-shell`).

## 0.5 Naming conventions (Python ↔ Nix)

`config.BaseModel` (`config.py:10-21`) generates camelCase aliases from
snake_case fields (`populate_by_name=True`, `frozen=True`, `strict=True`). Every
new field follows this: declare it snake_case in Python; it is read from
camelCase JSON. The NixOS module emits **camelCase** keys
(`05-nixos-module.md`). Worked example: Python `pre_dump_command` ⇄ JSON
`preDumpCommand` ⇄ Nix option `preDumpCommand`.

## 0.6 Grounding

Every factual claim about external code in this spec is pinned to a commit. The
full citation list is §8. The repositories and the commits this spec was written
against:

| Repo | Path | Commit (HEAD at authoring) |
| --- | --- | --- |
| destiny-core | `~/projs/destiny-core/wip` | `63f414d` (2026-06-10) |
| clan-destiny | `~/projs/clan-destiny/wip` | `05d3f72` (2026-06-02) |
| destiny-config | `~/projs/destiny-config` | `08aca12` (2026-06-02) |
| openbao | `~/src/golang/openbao` | `988c88d7ef` (2026-04-20) |
| rsync | `~/src/c/rsync` | `3305a7a0` (v3.4.1, protocol 32) |
| clan-core | `~/src/nix/clan-core/main` | `8d5cb86a1` (2026-05-30) |
| dobles | `~/src/python/dobles` | `4b5a491` (v4.0.2) |
| click | `~/src/python/click` | `cdab890` (8.3.x) |
| pytest | `~/src/python/pytest` | `c5da826ea` (9.1.0.dev) |
| cpython | `~/src/python/cpython` | `c63aec69bd5` (3.14.6) |

When the implementing agent reads these files, line numbers may have drifted;
re-anchor on the named symbol, not the bare line number.

## 0.7 Replaying this specification

The base revisions this spec was implemented against are the §0.6 ones:
destiny-core `63f414d`, clan-destiny `05d3f72`, destiny-config `08aca12`.

`pre_implementation_clan_destiny_backups_wip.patch` (in this directory) captures
the uncommitted working-tree state that existed at implementation time: a diff of
clan-destiny's `library/nix/nixosModules/backups.nix`. To replay from a clean
checkout, restore that WIP state before implementing per §1–§7 — check out the
clan-destiny base revision and apply the patch from the clan-destiny repo root:

    git -C <clan-destiny> checkout 05d3f72
    git -C <clan-destiny> apply <this-dir>/pre_implementation_clan_destiny_backups_wip.patch

The patch is verified to apply cleanly on clan-destiny `05d3f72` (its pre-image
matches `05d3f72:library/nix/nixosModules/backups.nix`); it touches only that one
file. destiny-core and destiny-config start from their §0.6 revisions with clean
working trees.
