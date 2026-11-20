<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 6. Wake, inhibit, suspend

This section states how the build host is kept awake for as long as
work runs on it, and how the master wakes it. The build host,
`wks-sfo-wintermute`, can be in suspend-to-RAM when work arrives. The
continuous integration takes a sleep lock around each unit of work,
stops its worker before a suspend, and wakes the host with a magic
packet. It does not decide when the host suspends.

## 6.1 The contract with the suspend policy

The policy that suspends the build host when it is idle is not part of
this specification, and no module of clan-destiny or of destiny-core
implements it. The modules of this specification are correct with a
build host that never suspends, and with any policy that honours the
four rules below.

1. **The policy suspends through logind, and honours block inhibitors
   on `sleep`.** Every workload that must not be interrupted takes a
   logind block inhibitor on `sleep`, and the policy needs to know
   nothing else about the workload. logind enforces the lock itself: the
   default of `systemctl --check-inhibitors=` is `auto`, with which
   logind does the check and respects the locks also for an invocation
   that is not interactive, such as one from a timer
   (systemd, `man:systemctl(1)`). The aggregate state is the
   `BlockInhibited` property of `org.freedesktop.login1.Manager`, a
   colon-separated list that holds `sleep` while such a lock exists.
   Delay locks do not forbid a suspend and are not part of the contract.
2. **The policy does not suspend during a wake grace after a resume.**
   Between a magic packet and the first lock, nothing holds the host
   awake. The grace is measured from the resume, on a clock that a step
   of the wall clock does not move, such as `CLOCK_MONOTONIC`: NTP steps
   the wall clock after a resume, and a step forward would end the grace
   early. The grace is 600 seconds or more, which is two times
   `WOL_START_TIMEOUT_SEC` (§5.1, §6.5). A boot is a wake and gets the
   same grace.
3. **The wired interface of the build host accepts a magic packet.**
   The NixOS option is
   `networking.interfaces.<name>.wakeOnLan.enable`, whose default policy
   is `magic`. Without it, a suspend is a one-way trip, and
   `start_instance` reports the host as not connected (§5.1). The
   hardware address of that interface is in the host key table (§6.5).
4. **A lock producer needs no privilege other than the grant of §6.4.**
   The policy does not require a workload to register with it.

The session class of a build is not a presence signal that a policy can
use in place of rule 1. A command that arrives over ssh with no pty is
in a logind session of class `background`, not `user`, so a rule on
"a user is logged in" does not see it.

## 6.2 The lock producers and the waker

The lock producers of this topology are those of §6.4: the command of
each step that runs on the build host, and the evaluation subprocess of
the evaluator. §6.3 specifies a third one, for a `nix-grpc-daemon`
receiver that suspends, which no cache host does.

The `remote-builder` clan service takes no lock. A build that one of
its clients offloads to the build host over `ssh-ng` does not keep the
host awake by itself, and nothing in this design reaches the build host
through that service.

The waker is the latent worker of §5.1. It does not probe the store of
the build host: the attachment of the worker is a stronger readiness
signal than a reachable host. A long-lived worker connection holds no
lock of its own, so the unit of the worker is stopped on the way into
suspend, and a host that sleeps while the master still holds its worker
is detected (§5.1).

## 6.3 The gRPC daemon lock

No host needs this lock in the topology of §3.1. The `nix-grpc-daemon`
receivers are the cache hosts, which do not suspend, and the host that
can suspend, the build host, is the sender and runs no daemon. The lock
is therefore implemented and off by default,
`clan-destiny.nix-grpc-store.receiver.inhibitSleep`, so that a receiver
on a host that suspends needs one option to be safe.

It is not an `ExecStart` wrapper. `systemd-inhibit` runs its command as
a **child**, holds the lock for the lifetime of that child, and releases
it afterwards (systemd, `man:systemd-inhibit(1)`), so a wrapped
`ExecStart` makes `systemd-inhibit` the `MAINPID` of the unit. The unit
of the daemon is `Type=notify` with `WatchdogSec=30` (nix-grpc-store,
`nixos/server.nix:59-60`), and `NotifyAccess` defaults to `main`, so the
readiness notification and every watchdog ping would arrive from a
process from which systemd does not accept them. The unit would fail to
start, and the failure would look like a broken daemon, not like a
wrapper that must not be there.

The lock is a companion unit instead,
`nix-grpc-daemon-inhibit-sleep.service`, in clan-destiny
`library/nix/nixosModules/nix-grpc-store.nix`:

    bindsTo  = [ "nix-grpc-daemon.service" ];
    after    = [ "nix-grpc-daemon.service" ];
    wantedBy = [ "nix-grpc-daemon.service" ];

Its `ExecStart` is
`systemd-inhibit --what=sleep --who=nix-grpc-store --why=remote-nix-store --mode=block sleep infinity`.
`wantedBy` starts the companion with the daemon. `bindsTo` stops the
companion when the daemon stops for any reason, a crash included, so the
lock cannot continue after the work that it describes. The unit of the
daemon is not changed, which keeps its notification protocol intact.

The companion runs as root, so it needs neither the polkit grant of §6.4
nor a place in `sleep-inhibitors`. The daemon itself runs as the system
user `nix-grpc-daemon` (nix-grpc-store, `nixos/server.nix:63-64`), and
a grant that this user would use only through a companion is a
privilege with no purpose. Nothing is added to §15.1 for this.

### The daemon's lifetime

`--idle-timeout` is exact and not heuristic.
`IdleTracker::idleFor` (nix-grpc-store, `src/daemon/idle.hh:10-46`)
returns zero while any remote procedure call is in flight, each counted
by an RAII guard, and otherwise the time since the last one finished.
It reads `steady_clock`, so it is monotonic and the clock step that NTP
applies after a resume does not move it, which is the property that
rule 2 of §6.1 requires for the same reason.

The option requires socket activation and says so
(`src/daemon/main.cc:1167-1170`). The repository supplies the NixOS
wiring: `services.nix-grpc-daemon.idleTimeout` (`nixos/common.nix:47-57`),
which defaults to 600 seconds when `scheduler`, the address of a remote
scheduler, is `null`, and to `null` otherwise, with the socket unit
created when it is not null (`nixos/server.nix:13`). The receivers set
it from `clan-destiny.nix-grpc-store.receiver.idleTimeoutSec`, whose
default is 300.

300 seconds must exceed the longest gap between two remote procedure
calls within one client session, or the daemon exits under a live
client. §10.2 makes that gap potentially long:
`nix copy --substitute-on-destination` substitutes inside a single
`QueryValidPaths` call, and that call is in flight for the whole
substitution, so the tracker counts it as work and the timeout does not
apply during it.

A first `SIGTERM` stops the daemon from taking new builds and marks it
as not serving, and `serve` returns when no build lease is held and no
`BuildDerivation` or `FetchNars` call is in flight
(`src/daemon/main.cc:1050-1092`), so a stop by the supervisor does not
truncate a build or a download. Any other call, the `QueryValidPaths` or
`AddMultipleToStore` of a copy among them, is cancelled when the process
exits, and the client retries it (§10.1).

## 6.4 The lock around the work itself

Evaluation (the vars gate included, which runs inside it, §11.3),
builds, signing and the copy run as ordinary processes on the build
host and not as a connection to a daemon that §6.3 could cover. An
evaluation is the dangerous case: twelve minutes of processor time with
no network traffic and no input, which is what an idle heuristic is
built to detect.

Invariants: L-4 (§18).

The lock goes around the **process that does the work**, and never around
a service. There are two producers, for the same reason:

- every shell step that runs on the build host prefixes its command with
  `systemd-inhibit --what=sleep --who=<step> --why=<builder>: <step>`.
  `SleepLockedShellMixin` applies the prefix (§13.5; destiny-core,
  `library/python/buildbot/master/clan_destiny/buildbot/master/steps/utils.py`,
  with the function `inhibited`). The mixin overrides
  `makeRemoteShellCommand`, so the prefix is applied where a command is
  made, and no step can make a command without it. The mixin refuses a
  command that is a shell string with a `TypeError`: `systemd-inhibit`
  would run a program that has the full command line as its name. The
  steps are `EvalJobs`, `Build`, `Sign`, `Copy`, `AddSignatures`,
  `RegisterRoot` and `DropOutLinks`. A step that runs on the
  master-local worker sets `sleep_lock = False`, which `DeployProbe` and
  `Deploy` do: the master host does not suspend, and its buildbot
  account has no grant on the inhibit action, so a lock there would make
  the command fail instead of protecting it;
- the evaluator wraps its own `nix-eval-jobs` subprocess with
  `systemd-inhibit --what=sleep --who=clan-destiny-evaluator --why=evaluating <commit>`,
  applied by `argv` in `clan_destiny.buildbot.evaluator.evaluate` when
  the `inhibitSleep` setting is true, which is the default of
  `clan-destiny.ci.clan-evaluator.inhibitSleep`. The step that asks for
  the evaluation already holds a lock for as long as its client waits,
  so this second one covers an evaluation for which the step no longer
  waits, which the deadline of the evaluator then ends. The evaluator
  sends its signals to the process group, because `systemd-inhibit`
  stays as the parent of `nix-eval-jobs`.

`systemd-inhibit` runs its command as a child, holds the lock until the
child exits and exits with the status of the child, so a step reads the
same result through it. The `MAINPID` problem of §6.3 does not occur
here: a step command speaks no readiness protocol to systemd.

A lock on the worker unit would be held for as long as the worker is
connected, which is all the time that the host is awake (§5.1). A lock
on the evaluator unit would be held for the lifetime of the service,
which runs all the time (§8.4). Each of them would keep the host awake
permanently.

The signer takes no lock, and is not on this host. What it does here is
reached over ssh, a record read and a recursive signature against the
store of this host, while the `ssh` of the `Sign` step to the signer
still waits for its answer, and that command holds the lock of this
host. So the host is awake for the connections of the signer back to it
(§7.6).

A lock for each command leaves the time between two commands open: the
milliseconds between the exit of the command of one step and the start
of the next, and the work of the master itself inside a step. A suspend
in that interval stops the unit of the worker on the way down (§5.1), so
the build in progress loses its worker and is retried, instead of
waiting on a connection to a host that sleeps. §16 records that
interval.

### The polkit grant

A block inhibitor on `sleep` is guarded by the polkit action
`org.freedesktop.login1.inhibit-block-sleep`, whose defaults are
`allow_any=auth_admin_keep`, `allow_inactive=yes`, `allow_active=yes`
(systemd, `src/login/org.freedesktop.login1.policy`).

A systemd system service has no session. It is therefore neither active
nor inactive, and `allow_any` applies. An unprivileged service cannot
take the lock without a grant, and `systemd-inhibit` fails with an
authentication error and does not run the command. The failure looks
like a broken step, not like a missing permission.

The module `clan-destiny.sleep-inhibitors`, in clan-destiny
`library/nix/nixosModules/sleep-inhibitors.nix`, creates a group and
grants it the action. `shared.nix` imports the module on every machine,
and the worker module and the evaluator module enable it:

    security.polkit.extraConfig = ''
      polkit.addRule(function(action, subject) {
        if (action.id == "org.freedesktop.login1.inhibit-block-sleep" &&
            subject.isInGroup("sleep-inhibitors")) {
          return polkit.Result.YES;
        }
      });
    '';

The group is `clan-destiny.sleep-inhibitors.group`, `sleep-inhibitors`
by default. The module declares the group, with the gid that
destiny-config provides in the usergroups table (§15.1): NixOS does not
create a group from `extraGroups` alone, and `isInGroup` then never
matches. `buildbot-worker` and `clan-evaluator` are the members, each
through the `extraGroups` of its own module, when the `inhibitSleep`
option of that module is true. A unit that runs as root does not need
the grant, because polkit does not apply to uid 0. The group exists so
that the rule is written once.

## 6.5 The wake path

The master sends the magic packet from `WolLatentWorker.wake`
(destiny-core,
`library/python/buildbot/master/clan_destiny/buildbot/master/workers.py`).
The packet is six bytes of `0xff`, then the hardware address of the
build host sixteen times. It goes as a UDP datagram to the limited
broadcast address `255.255.255.255`, port 9, from a socket that
`SO_BINDTODEVICE` binds to an interface of the master host on the
link-layer segment of the build host. The binding is necessary: without
it, the limited broadcast follows the default route, which can be the
tailnet interface. The packet is a link-layer broadcast and cannot be
routed, so the master host and the build host are on the same segment.
The packet goes again each 10 seconds until the worker attaches (§5.1).

Invariants: L-3 (§18).

The two values are settings of the master, `workers.latent.wakeOnLan`,
which the master module renders:

| Setting | Option of `clan-destiny.ci.buildbot-master` | Default |
|---|---|---|
| `mac` | `worker.wakeOnLan.macAddress` | the first `macAddresses` entry of the build host in the host key table, `clan-destiny.typed-tags.knownHosts`, which destiny-config provides |
| `interface` | `worker.wakeOnLan.interface` | the first interface of the master host in the typed-tags role `lan`, `clan-destiny.typed-tags.interfacesByRole.lan` |

The master module asserts that the host key table has a hardware
address for the build host, and that the master host has an interface
in the `lan` role. It warns when the table has more than one address,
because the packet goes to the first one. The settings model accepts a
hardware address only as six pairs of lower-case hexadecimal digits with
colons, and an interface name of 1 to 15 characters. `WolLatentWorker`
refuses an empty interface name: with one, `SO_BINDTODEVICE` removes the
binding, and the error would be about a permission.

The wake grace of rule 2 of §6.1 covers the interval between the first
packet and the first lock. It is 600 seconds, two times the
`start_instance` timeout of §5.1. A machine that failed to attach
therefore suspends again by the policy, and the next build wakes it
again.

On resume, the companion unit of §5.1 starts the worker, which connects
by itself: it does not wait for a build. The master accepts that
connection at any time, because `build_wait_timeout` is negative (§5.1),
so the first build after a resume finds the worker attached and starts
after the liveness check. When a build arrives first, `start_instance`
waits for that same connection.
