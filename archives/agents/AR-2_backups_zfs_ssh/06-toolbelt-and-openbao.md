<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §6 Toolbelt and OpenBao — no change required

This section exists to record, authoritatively, that the ZFS backend needs **no**
change to `@destiny-core//library/python/toolbelt` or to the OpenBao
provisioning, and to explain why — so an implementer does not invent work here.
Baselines: `toolbelt/commands/backups.py`, `toolbelt/commands/vault.py` at
destiny-core `6464929`; the OpenBao provisioning of `AR-1§6`.

## 6.1 Why nothing changes

The entire OpenBao surface the backups system provisions is:

- the SSH CA engine at `ssh-backups-ca` (`AR-1§6.2` step 3),
- the `sshd-agent` signer role with `default_critical_options.force-command =
  "/run/current-system/sw/bin/clan-destiny-backups sshd-agent"`,
  `allowed_critical_options = "none"`, empty extensions (`AR-1§6.2` step 6, `AR-1§6.3`),
- the `ssh-backups-signer` policy granting `create`/`update` on
  `ssh-backups-ca/sign/sshd-agent` (`AR-1§6.2` step 7),
- the shared `backups` AppRole carrying that policy (`AR-1§6.4`).

The ZFS backend changes **none** of these inputs:

1. **Same forced command.** A ZFS op is still served by
   `clan-destiny-backups sshd-agent` (§3.1). The role's `force-command` is
   unchanged; the agent merely learned to dispatch on `job.type` (§3.10). The
   certificate that drives a ZFS op is byte-for-byte the same certificate that
   drives an rsync op. This includes the `retention` op: although it runs
   `zfs destroy` server-side, it is still just the forced `sshd-agent` acting
   under the same cert, and its destroy is bounded server-side to the pinned
   dataset's own expired sync snapshots (§2.7) — no new role, critical option,
   extension, or AppRole is introduced.
2. **Same certificate request.** The client mints the cert exactly as today —
   `ssh_ca.Client.issue_cert` with **no** `critical_options` and a 1 h ttl
   (`ssh_ca.py:49-89`) — for both rsync (`job.py:365-366`) and ZFS (§1.5). The
   `allowed_critical_options = "none"` lockdown (`AR-1§6.3`) applies identically;
   there is no ZFS-specific critical option or extension.
3. **Same AppRole and policy.** A ZFS job authenticates with the same shared
   `backups` AppRole role-id/secret-id (the `clan-destiny-backups-common`
   generator, `backups.nix:357-370`) and signs against the same `sshd-agent`
   role. The policy's single capability (sign on `ssh-backups-ca/sign/sshd-agent`)
   is exactly what a ZFS client needs and nothing more.

So `clan-destiny backups init-ca` (`AR-1§6.2`) and `vault rotate-approle` (`AR-1§6.4`)
are unchanged, the relocated `ssh-backups-signer.hcl` policy
(`toolbelt/vault_policies/`, `AR-1§6.5`) is unchanged, and no new policy, role,
engine, or AppRole is introduced.

## 6.2 Why this is safe (the trust argument carries over verbatim)

`AR-1§6.4`'s safety argument for one shared AppRole rested on: *the only thing the
AppRole can produce is a short-lived cert that runs `clan-destiny-backups
sshd-agent` as root on a CA-trusting host, and that agent independently
re-authorises every request.* Teaching the agent to also speak ZFS ops does not
weaken any clause of that argument:

- The cert still produces only `clan-destiny-backups sshd-agent` — it cannot run
  `zfs` (or anything else) directly; it can only ask the agent to.
- The agent still re-authorises every request by host-key identity, job
  ownership, host role, and readiness before acting (§3.10 steps 1–5, shared with
  rsync), then validates the ZFS op by direction gate and dataset pinning (§3.5,
  §3.6) — a *stricter* validation than rsync's, because the client never supplies
  a raw argv (§3.4).
- A stolen AppRole still cannot run arbitrary commands, cannot touch any dataset
  other than a job's pinned `remote_path`, and cannot impersonate another host.

Adding the ZFS backend therefore grants no host any new credential and no AppRole
any new power; the "sharing the AppRole across all hosts grants no host more than
it already had" conclusion (`AR-1§6.4`) stands unchanged.

## 6.3 The one operational note

When the first ZFS job is deployed, the operator runs nothing new in the toolbelt.
The host comes to participate in SSH transport (§5.3), so its existing
`clan-destiny-backups-common` (AppRole creds) and `clan-destiny-backups-ca` (CA
public key) shared vars — already generated fleet-wide for the rsync rollout —
are deployed to it by the module with no `init-ca`/`rotate-approle` re-run. If the
fleet had not yet provisioned the CA at all, the operator would run the existing
`AR-1§6.2`/`AR-1§6.4` sequence once; that sequence is backend-agnostic.
