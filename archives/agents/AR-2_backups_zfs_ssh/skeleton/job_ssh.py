# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Normative skeleton: SshBackupJob (thin shared base) and the ZfsBackupJob
shape (spec §1.2, §2.8).

SshBackupJob owns ONLY what rsync and zfs share: the cert client, the dial
target, and the AR-1§3.5 sender helper. ControlMaster lives in SshChannel and is
used by ZfsBackupJob only (§1.4). RsyncBackupJob (not shown) is the existing
class with its constructor body deleted and its base changed to SshBackupJob
(§1.3) — observable behaviour unchanged.

restore-pull is refused client-side (§2.5.3). Retention is applied IN-BAND after
a successful dump — via the agent's `retention` op on dump-push, or a local prune
on dump-pull (§2.7) — driven by the job's GFS `ZfsRetention` policy (count-based,
no wall clock; a None policy keeps everything, §4.3.1). The inventory is read as a
DatasetInventory carrying the dataset-level resume token (§2.6).

Per-job concurrency safety (a per-dataset flock in BackupJob.__enter__) and
orchestrator per-job isolation + wall-clock timeout live OUTSIDE this class (§2.9).
"""

import socket
import subprocess

from pathlib import Path
from typing import override

from clan_destiny.backups import config, rsync, ssh_ca, zfs
from clan_destiny.backups.channel import SshChannel
from clan_destiny.backups.job import BackupAction, BackupJob


class SshBackupJob(BackupJob):
    """Shared base for SSH-transport jobs (rsync, zfs). Abstract: subclasses
    implement _dump/_restore/subject/render_interactive_scripts."""

    def __init__(
        self,
        name: str,
        type: config.BackupType,
        job: config.BackupJob,
        ssh_config: config.SSH,
    ) -> None:
        super().__init__(name, type, job)
        assert job.remote_host is not None and job.remote_path is not None
        self.remote_host = job.remote_host
        self.remote_endpoint = job.remote_endpoint
        self.remote_path = job.remote_path
        self.direction = job.direction
        self._ssh = ssh_config
        self.ssh_ca = ssh_ca.Client(ssh_config)
        self.private_key = ssh_config.private_key

    def dial_target(self) -> str:
        # Connect to the endpoint when set, else the identity; identity stays
        # remote_host (spec-addendum-remote-endpoint.md; rsync.py:121).
        return self.remote_endpoint or self.remote_host

    def server_is_sender(self, action: BackupAction) -> bool:
        # The AR-1§3.5 matrix, transport-independent (rsync.py:27-36).
        return rsync.server_has_sender(action, self.direction)


class ZfsBackupJob(SshBackupJob):
    def __init__(
        self, name: str, job: config.BackupJob, ssh_config: config.SSH
    ) -> None:
        super().__init__(name, config.BackupType.ZFS, job, ssh_config)
        self.raw = job.zfs_raw_send

    # ---- BackupJob extension points -------------------------------------

    @override
    def _dump(self, local_path: Path) -> None:
        self._replicate(BackupAction.DUMP, local_path)

    @override
    def _restore(self, local_path: Path) -> None:
        self._replicate(BackupAction.RESTORE, local_path)

    @override
    def subject(self, status: str) -> str:
        # NOTE: prefer config.fqdn (authoritative, AR-1§1.2) over gethostname() once
        # the job is threaded the fqdn; the sync-snap name already uses config.fqdn
        # (§2.2). Cosmetic here (subject line only).
        return (
            f"{self.type.value} backup job #{self.name} {status} "
            f"({self.direction.value} by {socket.gethostname()})"
        )

    @override
    def render_interactive_scripts(
        self, dest: Path, *, config_path: Path
    ) -> None:
        # Signature MATCHES the base/rsync override (job.py:117-123, 458-463) and the
        # sole caller (interactive.py:52): no `self_bin`. Renders dump.sh/restore.sh
        # reproducing the §2.4 pipeline with its own ControlMaster +
        # interactive-issue-cert (§2.8). Developer convenience; not security-critical.
        ...

    # ---- the algorithm (§2.3-§2.7) --------------------------------------

    def local_dataset_ready(self) -> bool:
        # Type-aware readiness for the orchestrator preflight (§4.4): the local
        # dataset must exist (is_mounted does not apply to a dataset name).
        return (
            subprocess.call(
                ["zfs", "list", "-H", "-o", "name", str(self._job.local_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            == 0
        )

    def _replicate(self, action: BackupAction, local_path: Path) -> None:
        """Drive §2.3-§2.7 over one SshChannel and one minted cert.

        local_path is the local DATASET name. A pre-hook stdout path override is
        rejected for zfs (§2.8): a hook cannot redirect a dataset send.
        """
        assert self._result is not None

        # restore-pull is unsupported (§2.5.3). Refuse client-side with a clear
        # message; the agent ALSO rejects a recv on a restore (defense in depth,
        # ZfsRecvRequest._build_argv). Pull jobs back up but cannot be restored
        # through this tool.
        if (
            action == BackupAction.RESTORE
            and self.direction == config.BackupDirection.PULL
        ):
            self._log_failure(
                "restore is not supported for zfs pull jobs "
                "(restore-pull is unsupported)"
            )
            return

        configured = self._job.local_path
        if str(local_path) != configured:
            self._log_failure(
                "pre-hook path override is not supported for zfs jobs"
            )
            return

        # One cert for the whole job. The cert need only be valid at CONNECTION
        # time: an established SSH session continues past cert expiry (verified
        # against openssh: validity is checked only at auth, §1.5), and each
        # ControlMaster op is a session channel on the already-authenticated
        # master (no re-auth), so the 1 h ttl covers a multi-hour send that starts
        # within the hour (§1.5). A mid-transfer master DROP needs a fresh cert to
        # reconnect: v1 lets the next scheduled run mint its own and RESUME via the
        # receive_resume_token (§2.6). An OPTIONAL in-run retry (re-mint cert + open
        # a NEW master + resume `send -t`) is described in §1.5; it is safe because
        # each new master re-auths independently, but it is gated on the
        # resume-source-snapshot survival invariant (§2.6) and is not required for
        # v1. Do NOT raise the ttl instead — a longer-lived cert is a longer-lived
        # credential and buys nothing for an already-established master (§1.5).
        with (
            self.ssh_ca.issue_cert(
                f"{socket.gethostname()}-{action.value}-{self.name}"
            ) as cert,
            SshChannel(
                dial_target=self.dial_target(),
                identity_files=[self.private_key, cert],
                # zfs-specific transport policy: zfs send -c already compresses,
                # so disable SSH compression (§1.4.3). SshChannel itself stays
                # backend-agnostic.
                ssh_options=["-o", "Compression=no"],
            ) as chan,
            self._result.run.tmp_capture_files(),
        ):
            server_sends = self.server_is_sender(action)
            # 1. Inventory both ends as DatasetInventory (snapshots + dataset-level
            #    resume token, §2.1/§2.6). The end the client does not own is
            #    reached via the `list` op (§3.3). An absent remote dataset (first
            #    run) parses to an empty inventory (bootstrap, §2.3).
            local_inv = zfs.DatasetInventory.from_zfs_list(
                self._zfs_list_local(), pinned_dataset=configured
            )
            remote_inv = zfs.DatasetInventory.from_zfs_list(
                self._run_list(chan, action), pinned_dataset=self.remote_path
            )

            # 2. Strategy + per-cell mechanics (§2.3-§2.6). resume-token-first,
            #    then GUID match for incremental, else full; refuse (never destroy)
            #    on divergence. Returns True on a successful transfer.
            ok = self._run_transfer(
                chan, action, server_sends, local_inv, remote_inv
            )

            # 3. In-band retention — ONLY after a SUCCESSFUL dump (§2.7). A failed
            #    dump never prunes, so history is preserved while backups are
            #    broken. Restore never prunes.
            if ok and action == BackupAction.DUMP:
                self._apply_retention(chan, server_sends)

    def _apply_retention(self, chan: SshChannel, server_sends: bool) -> None:
        """Retention is always performed by whichever host OWNS the backup copy
        (§2.7), driven by the job's GFS policy `self._job.zfs_retention` (§4.3.1) —
        COUNT-based, so NO wall clock is read on either side. A None policy means
        "keep everything" → no-op.

        dump-push: the server owns the backup dataset -> the parameterless
        `retention` op lets the AGENT compute and prune server-side (the client
        names nothing; the agent reads the policy from its own copy of config).
        dump-pull: the client owns the local backup dataset -> prune locally with
        the same GFS policy. The dump-pull backup holds REPLICAS of the server's
        snapshots (no tool prefix), so the local prune passes name_prefix=None
        (the dedicated backup dataset's whole snapshot set is in scope); the agent
        path stays prefix-scoped for server-side safety (§2.7). Both always keep
        the createtxg-newest base.

        A prune failure is a WARNING, never a job failure (§2.7): the data is
        already backed up, so a held snapshot or transient `zfs destroy` error must
        not raise a false alarm. We append to the run log and deliberately leave
        self._result.run.returncode untouched.
        """
        assert self._result is not None
        policy = self._job.zfs_retention
        if policy is None:  # "keep everything" — no pruning configured (§4.3.1)
            return
        if not server_sends:  # dump-push: server owns the backup dataset
            proc = chan.popen(
                zfs.ZfsRetentionRequest(
                    job_name=self.name, action="dump"
                ).encode(),
                stdin=None, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            _, err = proc.communicate()
            if proc.returncode != 0:
                self._result.log.append(
                    "WARNING: retention prune failed (backup OK): "
                    + err.decode(errors="replace").strip()
                )
            return
        # dump-pull: client owns the local backup dataset — local prune over ALL
        # its snapshots (replicas of the server's; no tool prefix), name_prefix=None.
        inv = zfs.DatasetInventory.from_zfs_list(
            self._zfs_list_local(), pinned_dataset=self._job.local_path
        )
        evicted = zfs.select_for_retention(
            inv.snapshots,
            keep_last=policy.keep_last,
            keep_daily=policy.keep_daily,
            keep_weekly=policy.keep_weekly,
            keep_monthly=policy.keep_monthly,
            keep_yearly=policy.keep_yearly,
            name_prefix=None,
        )
        if evicted and subprocess.call(
            zfs.retention_destroy_argv(
                self._job.local_path, [s.short for s in evicted]
            )
        ):
            self._result.log.append(
                "WARNING: local retention prune failed (backup OK)"
            )

    # thin helpers (omitted):
    #   _zfs_list_local() — runs zfs.list_argv locally; parses to inventory.
    #   _run_list(chan, action) — opens the `list` op. The agent returns exit 0 +
    #     EMPTY stdout when the leaf is absent (positive bootstrap, §3.3), so this
    #     returns "" for an absent dataset and RAISES on any non-zero exit
    #     (surfacing stderr); a failure is never silently read as empty inventory.
    #   _run_transfer(...) — assembles the §2.4 subprocess pipeline: chan.popen()
    #     on the server end, and a local `zfs send` / `zfs receive`. The local
    #     receive is `-s -u -o readonly=on -o canmount=noauto` for a dump-pull
    #     backup, but `-s -F` onto the client's own LIVE dataset for a restore-push
    #     (§2.4). Captures into self._result.run; returns True on success.
    #     MUST emit exactly one strategy line — `strategy=full|incremental|resume`
    #     — to the run log AND stderr before the data moves (§2.3), so the status
    #     email and the VM resume test can assert HOW the transfer happened.
    #     For a dump-PULL local receive (the client owns the backup), capture t0 at
    #     receive-start and, on success, stamp the just-received snapshot
    #     `zfs.received_at_set_argv(local_path, short, t0)` with the CLIENT's clock —
    #     symmetric to the agent's server-side stamp (§2.7), so the dump-pull
    #     backup's GFS also buckets on a receiver-trusted time, not the server's
    #     sender-authored `creation`. (restore-push receives the client's LIVE
    #     dataset, which is not a backup and is not stamped.)
    def _zfs_list_local(self) -> str: ...
    def _run_list(self, chan: SshChannel, action: BackupAction) -> str: ...
    def _run_transfer(
        self,
        chan: SshChannel,
        action: BackupAction,
        server_sends: bool,
        local_inv: zfs.DatasetInventory,
        remote_inv: zfs.DatasetInventory,
    ) -> bool: ...
