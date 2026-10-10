<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §1 SSH transport and the job hierarchy

Normative skeletons: `skeleton/job_ssh.py` (the `SshBackupJob` base and the two
subclasses' shapes), `skeleton/channel.py` (`SshChannel`). Baselines:
`clan_destiny/backups/job.py`, `ssh_ca.py`, `rsync.py` at destiny-core
`6464929`.

## 1.1 The current hierarchy and what changes

Today `job.py` (`6464929`) has a concrete base `BackupJob` (`job.py:56-308`)
with the RAII context manager, the generic `_run` hook pipeline, and the
pre-hook path-containment logic, plus two subclasses: `RsyncBackupJob`
(`job.py:311-488`) and `ResticB2BackupJob` (`job.py:491-623`). `BackupJob`
itself is transport-agnostic — it knows nothing about SSH.

The change inserts one intermediate class:

```
BackupJob                      (unchanged: RAII, _run, hooks, containment)
├── ResticB2BackupJob          (unchanged)
└── SshBackupJob               (NEW: shared SSH-transport concerns, §1.2)
    ├── RsyncBackupJob         (refactored onto SshBackupJob, §1.3)
    └── ZfsBackupJob           (NEW, §2)
```

`BackupJob` is untouched. `ResticB2BackupJob` is untouched. `RsyncBackupJob`
keeps its observable behaviour byte-for-byte (the VM test of `AR-1§7.6` must stay
green) — the refactor is mechanical: state that already lives in
`RsyncBackupJob.__init__` moves up to `SshBackupJob.__init__`.

## 1.2 `SshBackupJob` (the thin shared base)

`SshBackupJob(BackupJob)` owns exactly the concerns rsync and ZFS share, and no
more (the README §0.4 decision 1 rationale: the base is *shared secure
transport*, not *shared backup logic*). It is **abstract**: it does not
implement `_dump`/`_restore`/`subject`/`render_interactive_scripts`; the
subclasses do.

Constructor `__init__(self, name, type, job, ssh_config)`:

```python
class SshBackupJob(BackupJob):
    def __init__(self, name, type, job, ssh_config):
        super().__init__(name, type, job)
        assert job.remote_host is not None and job.remote_path is not None
        self.remote_host = job.remote_host           # the authenticated identity
        self.remote_endpoint = job.remote_endpoint   # dial target, or None
        self.remote_path = job.remote_path
        self.direction = job.direction
        self._ssh = ssh_config
        self.ssh_ca = ssh_ca.Client(ssh_config)      # JIT cert minting (AR-1§4.3)
        self.private_key = ssh_config.private_key
```

Every field above is lifted verbatim from the current
`RsyncBackupJob.__init__` (`job.py:312-328`). The base also provides two small
shared helpers used by both subclasses:

- `def dial_target(self) -> str: return self.remote_endpoint or self.remote_host`
  — the §B addendum split: ssh connects to `remote_endpoint` when set, else to
  `remote_host`, while `remote_host` stays the authz identity used by the
  request marker and the agent's `cfg.fqdn == job.remote_host` check
  (`spec-addendum-remote-endpoint.md`; mirrors `rsync.py:121` and
  `job.py:322-324`, `6464929`).
- `def server_is_sender(self, action) -> bool: return
  rsync.server_has_sender(action, self.direction)` — the single source of truth
  for the `AR-1§3.5` matrix, already implemented as `rsync.server_has_sender`
  (`rsync.py:27-36`). ZFS reuses this exact function (§2.5): the matrix is
  transport-independent — it is about which *end* sends data, not about rsync.

`SshBackupJob` does **not** own ControlMaster. rsync drives its own ssh via
`--rsh` (§1.3) and never needs a reused connection; only ZFS does (§1.4). Keeping
`SshChannel` out of the base avoids saddling `RsyncBackupJob` with machinery it
does not use.

`from_name_and_config` (`job.py:72-87`) gains a `zfs` arm:

```python
if job.type == config.BackupType.RSYNC:
    ...; return RsyncBackupJob(name, job, cfg.ssh)
if job.type == config.BackupType.ZFS:
    assert cfg.ssh is not None
    return ZfsBackupJob(name, job, cfg.ssh)
if job.type == config.BackupType.RESTIC_B2:
    ...; return ResticB2BackupJob(name, job, cfg.restic)
```

## 1.3 `RsyncBackupJob` refactor (behaviour-preserving)

`RsyncBackupJob(SshBackupJob)`:

- `__init__(self, name, job, ssh_config)` calls
  `super().__init__(name, config.BackupType.RSYNC, job, ssh_config)` and then
  does nothing else — the assignments at `job.py:318-328` are now the base's.
- `_dump`/`_restore`/`_transfer`/`subject`/`_render_one_script`/
  `render_interactive_scripts` are **unchanged** (`job.py:330-488`). `_transfer`
  still mints a per-run cert (`self.ssh_ca.issue_cert`, `job.py:365-366`) and
  runs one `rsync` whose `--rsh=ssh …` plumbing and `--rsync-path=<marker>`
  carry the request (`rsync.py:83-110`). rsync establishes its own SSH
  connection; there is no ControlMaster, exactly as today.

This refactor is pure code motion. After it, `git diff` on `RsyncBackupJob`
should show only the constructor body shrinking and the class's base changing
from `BackupJob` to `SshBackupJob`. Run the existing `dobles` unit tests and the
`checks.rsync-dump-restore` VM test (`AR-1§7`) to prove no behavioural drift.

## 1.4 `SshChannel`: one authenticated transport, many forced-command ops

`ZfsBackupJob` issues several SSH operations per run against the same server
(`list`, then `send` or `recv`, §2.5). It reuses one authenticated transport via
OpenSSH **ControlMaster** so the certificate is minted once and each op is a
cheap new session channel rather than a fresh TCP + handshake + auth. This
mirrors syncoid's `getssh` (`syncoid:1874-1946`, sanoid `d39b51a`), which opens
`ssh -M -S <socket> -o ControlPersist=…`, reuses it for every subsequent `zfs`
call, and tears it down with `ssh <host> -O exit` (`syncoid:304-312`).

`skeleton/channel.py` defines `SshChannel` as a context manager:

```python
class SshChannel:
    def __init__(self, *, dial_target, identity_files,
                 ssh_port=None, ssh_options=()): ...   # ssh_options: backend policy (§1.4.3)
    def __enter__(self) -> "SshChannel":   # opens the master, returns self
    def __exit__(self, *exc) -> None:      # ssh -O exit; rmtree the socket dir
    def base_ssh_argv(self) -> list[str]:  # ["ssh", "-F", "none", "-S", <sock>, <dial_target>]
    def popen(self, request_marker, *, stdin, stdout, stderr) -> subprocess.Popen:
        # ssh -F none -S <sock> <dial_target> <request_marker>  (one op, one channel)
```

`__enter__` (the master):

```
ssh -F none                        # hermetic: read no ssh_config (§1.4.3)
    -M -N -f                       # master, no remote command, background after auth
    -S <socket>                    # the control socket (see §1.4.2)
    -o ControlPersist=60           # keep the transport briefly after the foreground exits
    -o BatchMode=yes               # never prompt
    -o ExitOnForwardFailure=yes
    -o ConnectTimeout=30           # bound the initial TCP+auth
    -o ServerAliveInterval=30      # liveness over the encrypted channel...
    -o ServerAliveCountMax=6       # ...so a silently-dead peer drops in ~3 min,
    -o TCPKeepAlive=yes            #    NOT hangs the transfer forever (§1.4)
    <ssh_options...>               # backend policy, caller-supplied (zfs: -o Compression=no)
    -i <host_private_key> -i <certificate>
    <dial_target>
```

The `ConnectTimeout`/`ServerAlive*`/`TCPKeepAlive` options are **structural**
liveness guards (every backend wants them) and live in `SshChannel`, not in
`ssh_options`. They matter because `ControlPersist` only counts *idle* time and so
never fires during an active-but-stalled transfer: without `ServerAlive*`, a peer
that dies without a TCP RST (NAT/conntrack idle eviction on a slow link, a
black-holed firewall, a silently-rebooted peer) would leave `ssh` and `zfs`/`rsync`
blocked on a socket that never delivers data — hanging the job, and the whole
sequential run behind it, indefinitely. `ServerAliveInterval=30` +
`ServerAliveCountMax=6` bounds that to ~3 minutes; the orchestrator's per-job
wall-clock timeout (§2.9) is the backstop above it.

The cert and the host key are presented **at master setup**; authentication —
including the `ExposeAuthInfo` `SSH_USER_AUTH` population the agent reads
(`AR-1§5.7`) — happens once, and every multiplexed session inherits the same
authenticated identity. `__enter__` then verifies the master is live
(`ssh -S <socket> -O check <dial_target>`); a failure raises so the job records
a clean error instead of hanging (syncoid does the same echo-probe,
`syncoid:1928-1940`).

`popen(marker, …)` opens one session channel carrying the request marker as its
command and returns the `subprocess.Popen`:

```
ssh -F none -S <socket> <dial_target> <request_marker>
```

Because the server's certificate forces `clan-destiny-backups sshd-agent`
(`AR-1§6.2`), the marker string is **ignored as a command** but recorded by sshd in
that channel's `SSH_ORIGINAL_COMMAND` (§3.4). `popen` wires `stdin`/`stdout`/
`stderr` so the caller can pipe a `zfs send` stream in (for `recv`) or out (for
`send`); see §2.4 for the pipeline assembly.

### 1.4.1 Why ControlMaster and not a persistent in-channel RPC

It is tempting to open one session, run one long-lived `sshd-agent` that reads
framed requests over stdin and writes framed responses over stdout, and never
re-authenticate. **Do not.** The agent must `os.execvp` the `zfs` process so the
stream speaks directly over the SSH stdio (`AR-1§3.8`, preserved by §3.8 here); the
moment it execs, the agent process is replaced and the channel's stdio *becomes*
the zfs stream — there is no way back to a framing layer. Proxying bytes through
a surviving Python process instead would forfeit the exec-not-subprocess
property and add a copy.

ControlMaster sidesteps this entirely: each op stays a clean single-shot exec on
its **own** session channel, and the channels merely share one authenticated
transport. Crucially, each channel re-runs the forced command from scratch, so
each op independently re-enters the full `AR-1§3.3` critical path (CA pin →
identity → ownership → readiness → validate). The authentication work is
amortised; the **authorisation** work is not — default-deny holds per op, not
once per connection. `SSH_ORIGINAL_COMMAND` is a per-session value, so the same
master legitimately carries a `list` op and then a `recv` op with different
markers.

### 1.4.2 The control socket is a credential

Anyone who can open the client-side control socket can spawn new **root-
principal** sessions on the server over the already-authenticated transport.
syncoid places its socket in world-readable `/tmp`
(`/tmp/syncoid-<host>-<time>-<pid>-<rand>`, `syncoid:1918-1922`); for this
security-sensitive tool that is too loose. Create a `0700` directory under
`/run` (tmpfs, never persisted — the same placement rationale as the cert,
`AR-1§4.3`, honouring `CLAN_DESTINY_BACKUPS_RUNDIR` for the test suite, `ssh_ca.py:24-25`),
put the socket inside it, and `shutil.rmtree` it on `__exit__` alongside the
`ssh -O exit`. The control socket and the certificate share the same lifetime
and the same tmpfs directory.

RAII cleanup runs only on a normal unwind. A `SIGKILL` (OOM killer, an operator
force-killing a hung run, `systemctl kill -s KILL`) skips `__exit__`, and the
backgrounded `ssh -M -N -f` master is a *separate* process that would survive with
a live root-principal transport. Two mitigations: (1) run the service with
`KillMode=control-group` (the systemd default) so the master, started inside the
unit's cgroup, is killed with the unit; and (2) on startup, sweep stale
`clan-destiny-backups-ctl*` directories under `/run` and `ssh -O exit` any reachable
orphaned master before starting work. The `ServerAlive*` guards (§1.4) and
`ControlPersist=60` also bound how long an orphaned transport can linger.

### 1.4.3 Hermetic ssh, and the structural / policy option split

Every ssh invocation passes **`-F none`** so ssh reads *no* configuration file —
neither `~/.ssh/config` nor `/etc/ssh/ssh_config` (ssh(1): the `none` argument
disables all config files). The connection is then fully determined by the
explicit `-o`/`-i` flags the tool passes; ambient root ssh_config cannot silently
redirect it (a `ProxyCommand`, an overridden `User`/`IdentityFile`, a weakened
`StrictHostKeyChecking`). This *enforces* a property the design already assumes:
the `remote_endpoint` addendum deliberately removed a global ssh_config hack
(clan-destiny `1f59813`→`1510234`) in favour of explicit dialing plus
`knownHosts`. `-F none` does **not** affect host-key verification —
`UserKnownHostsFile`/`GlobalKnownHostsFile`/`StrictHostKeyChecking` are built-in
ssh defaults, not config-file-derived — so the VM test's
`ssh-keyscan -H … >> /root/.ssh/known_hosts` (`AR-1§7`, `nixos-test.nix:240`) keeps
working. Apply `-F none` to **both** `SshChannel` (master, per-op, and the `-O`
control commands) **and** rsync's `_make_base` ssh command (`rsync.py:83-110`; the
ssh argv is built at `rsync.py:91-101`, the one place the rsync path builds
`--rsh=ssh …`); it is the only change needed to the otherwise-unchanged
`RsyncBackupJob` (§1.3). The rsync path already passes its ssh options as combined
single strings (`"-o BatchMode=yes"`, `"-o ControlMaster=no"`, …), so add `-F none`
in the same style (and the rsync path relies on no ambient ssh_config today, so
the change is safe).

`SshChannel` owns only the **structural/hermetic** options every backend wants
(`-F none`, `BatchMode=yes`, the ControlMaster machinery, the identity files).
**Backend policy** is passed in via `ssh_options`: `ZfsBackupJob` supplies
`["-o", "Compression=no"]` because `zfs send -c` already compresses on the wire
(§2.4), but a future backend that wants SSH-level compression simply omits it.
Keeping `Compression=no` out of `SshChannel` is what lets the transport be reused
by other backup types without inheriting a zfs-specific assumption.

## 1.5 Where the certificate is minted

`SshBackupJob` exposes `self.ssh_ca` (an `ssh_ca.Client`, `ssh_ca.py:28-89`).
`RsyncBackupJob` mints one cert per `_transfer` via the `issue_cert` context
manager (`job.py:365-366`), keeping the cert valid for the single rsync run.
`ZfsBackupJob` mints **one** cert for the whole job and holds it open for the
lifetime of the `SshChannel` (§2.4): the cert need only be valid at *connection*
time — sshd checks certificate validity only during authentication, never again
on a live connection (openssh `sshkey.c:2424-2429`, called only from the auth
path), and each ControlMaster op is a session channel on the already-authenticated
master that performs **no re-auth** (the cert is never re-presented). So the
existing 1 h ttl (`ssh_ca.py:62-64`) covers a multi-hour `send`/`recv` as long as
the **master** was established within the hour; `ControlPersist=60` is an *idle*
timeout that never fires while a transfer channel is active (openssh
`clientloop.c:240-260`). The cert path is passed to
`SshChannel(identity_files=[private_key, cert])`. Both the cert file and the
control socket dir are cleaned up by RAII when the job's `with` block exits.

**If the master connection drops mid-transfer** (a network blip on a
bandwidth-constrained link), the active channel dies and the run fails.
Re-establishing requires a **new** master, which re-authenticates; the original
cert may by then have expired (openssh refuses the new auth, `auth2-pubkey.c` →
`sshkey.c:2428`). v1's model is: a drop fails the current run; the **next scheduled
run mints its own fresh cert and resumes** from the `receive_resume_token` (§2.6),
so no progress is lost. This is exactly why resume (§2.6) must work — without it,
every drop on a slow link would restart the transfer from zero.

An implementation **MAY** add bounded **in-run retry** as an enhancement: on a
mid-transfer drop, mint a *fresh* cert, open a *new* `SshChannel` master (it
re-authenticates cleanly — each master independently re-enters the full `AR-1§3.3`
critical path, §1.4.1, so nothing assumes a single master per job), and resume via
the `receive_resume_token`. It is safe because each new master re-auths with a new
cert; its only precondition is the resume invariant (§2.6) — the token's *source*
snapshot must still exist, which holds because the source sync-snapshot prune
(§2.5.1 step 5) and retention (§2.7) run only on *success* and always keep the
`createtxg`-newest. Do **not** instead raise the cert ttl: an established master
survives expiry regardless (the ttl need only cover *master setup*, which is
sub-second), and a longer-lived cert is a longer-lived credential if leaked — it
buys nothing for the happy path and weakens the bad one.
