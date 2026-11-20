<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# Agent RFCs (`AR-N`)

The documents in this directory are **Agent RFCs**: specification / planning
documents written with the help of large language models. Source code, tests,
and commit messages cite their numbered sections as `AR-<N>§<SECTION>`
(e.g. `AR-1§3.7`). Within a given RFC, a bare `§<SECTION>` refers to that same
document.

| RFC | Directory | Subject |
| --- | --- | --- |
| AR-1 | `AR-1_backups_refactor` | `clan-destiny-backups` refactor: the `BackupJob` spine, pre/post hooks, rsync-over-SSH-certificate transport, and the `sshd-agent` authn/authz/validation protocol. |
| AR-2 | `AR-2_backups_zfs_ssh` | SSH-transport refactor (`SshChannel`/ControlMaster) plus the ZFS replication backend and the `sshd-agent` ZFS RPC — a delta on top of AR-1. |
| AR-3 | `AR-3_fsflip` | `fsflip`: a small Go service to declaratively manage (CRUD) ZFS filesystem datasets. |
| AR-4 | `AR-4_buildbot_clan_ci` | Continuous integration for `clan-destiny` with buildbot: evaluation, build, signing policies and the signer, distribution to the zone caches, the vars gate, and the deploy agent. |
