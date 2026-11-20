<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 5. The workers

This section states which buildbot workers exist, how the worker of the
build host is brought up and kept honest across suspends, how a worker
reaches the master, and what the account of the worker needs from nix.

The master side is in destiny-core,
`library/python/buildbot/master/clan_destiny/buildbot/master/workers.py`,
with its constants in `constants/workers.py`. The worker side is in
clan-destiny, `library/nix/nixosModules/ci/buildbot-worker.nix`, options
`clan-destiny.ci.buildbot-worker`.

## 5.1 The wintermute worker

Invariants: L-3 (§18).

The worker on the build host is latent, so the master can bring it up
when a build needs it and the worker is not attached. `WolLatentWorker`
subclasses `buildbot.worker.latent.AbstractLatentWorker` and implements
its three hooks, `AbstractLatentWorker.start_instance`, `stop_instance`
and `check_instance` (`buildbot/worker/latent.py:244-256`):

| Hook | What it does |
|---|---|
| `start_instance(build)` | Sends a Wake-on-LAN magic packet, then waits for the worker to connect. It looks for the connection each 2 seconds (`WOL_POLL_INTERVAL_SEC`) and sends the packet again each 10 seconds (`WOL_RESEND_INTERVAL_SEC`). It returns `True` on connection. After 300 seconds (`WOL_START_TIMEOUT_SEC`) it raises `LatentWorkerCannotSubstantiate`. The message gives the hardware address, the timeout and the interface, and the three possible causes: the host is powered off, its Wake-on-LAN link setting is not applied, or its worker unit failed to start |
| `stop_instance(fast)` | Returns `True` and does nothing. The master never suspends the host (§6): a suspend driven by the master would need privilege on the machine |
| `check_instance()` | Always reports the instance as good. buildbot polls it between the return of `start_instance` and the attachment of the worker, and turns a false answer into the RETRY below. `start_instance` returns only when the worker is attached, so there is no interval for it to report on |

The packet is repeated because it is a broadcast datagram with no reply.
It can be lost, and one that arrives while the host is still on its way
into suspend reaches an interface that is not yet armed for it. In the
two cases the host stays asleep and only another packet wakes it. A
second packet to a host that is awake has no effect.

**The exception type is load-bearing.** `Build.startBuild` turns a
substantiation that failed with `LatentWorkerCannotSubstantiate`
(`buildbot/interfaces.py:66`) into EXCEPTION, and any other failure,
`LatentWorkerFailedToSubstantiate` included, into RETRY
(`buildbot/process/build.py:493-503`). `Builder.buildFinished`
queues the build requests of a RETRY again through `_resubmit_buildreqs`
(`buildbot/process/builder.py:497-516`), so a host that stays away
would be retried for as long as it does. `Build.buildFinished` puts
the worker in quarantine after any build that ends in EXCEPTION
(`build.py:873-877`), so the next attempt waits longer.

`build_wait_timeout` is negative: `WolLatentWorker.__init__` always sets
it to `WOL_BUILD_WAIT_TIMEOUT_SEC`, which is -1. Two behaviours of
buildbot follow from the sign:

- the master never disconnects an idle worker. `_setBuildWaitTimer`
  sets no timer for a value of zero or less (`latent.py:454`);
- the master accepts a worker that connects when no build asks for it.
  With a value of zero or more, `AbstractLatentWorker.attached` refuses
  a connection that arrives while the worker is not being substantiated
  (`latent.py:360-366`), and the worker then exits.

The build host is awake most of the time, and its worker connects at
each boot and at each resume (see below). With a negative value that
connection stays, and the next build finds the worker attached.
`AbstractLatentWorker._substantiate` then declares the worker
substantiated when `start_instance` returns, without a wait for an
attachment (`latent.py:305-308`). `start_instance` still sends one
packet, and returns at once because the connection exists.

`AbstractLatentWorker.substantiate` waits for the connection
(`latent.py:262`), so no separate readiness probe is necessary. The
attachment of the worker is the readiness signal, and it is a stronger
one than a reachable host: it proves that the worker process runs.

### An attachment the master cannot see is gone

The master keeps the connection of an idle worker for as long as the
worker keeps it. A host that suspended with its worker still connected
would leave the master with a connection to a host that is not there.
`AbstractLatentWorker.substantiate` uses a substantiated worker again as
it is (`latent.py:268`) and sends no magic packet for it, and the ping
of `Build.startBuild` before a build has no deadline, so the next build
would wait for the kernel to give up on the connection, about fifteen
minutes at the Linux default of fifteen retransmissions
(`tcp_retries2`), and then be retried. Three things prevent that.

**The worker unit is bound to sleep.** `buildbot-worker.service` has
`Conflicts=sleep.target` and is ordered `Before=sleep.target`, so
systemd stops it on the way into suspend, while the network is still up,
and the master sees the connection close. A companion unit,
`buildbot-worker-resume.service`, starts the worker again on resume. It
is a `oneshot` with `RemainAfterExit`, wanted by `sleep.target`, ordered
before it, with `StopWhenUnneeded`. Its `ExecStart` does nothing, and
its `ExecStop` runs `systemctl start --no-block buildbot-worker.service`
when `sleep.target` stops, which is at the resume. That is the pattern
that `systemd.special(7)` gives for work on the way out of a sleep.
`--no-block` is necessary because the command runs in the transaction
that ends the sleep. The stop of the worker interrupts nothing: the host
does not reach `sleep.target` while a step holds its block inhibitor
(§6.4). The unit has `Restart=always`, but systemd does not restart a
unit that it stopped itself, so the companion unit is necessary. A
worker that does not come back after a resume is started by hand
(§20.10).

**The master bounds the reuse.** Before a build starts on a worker that
the master believes attached and idle, `WolLatentWorker.substantiate`
asks the worker to answer a `print` request within 10 seconds
(`WOL_LIVENESS_TIMEOUT_SEC`). When the worker does not answer, the
master logs that, drops the connection, and continues the substantiation
as for a worker that is gone, which is a wake. This covers what the unit
binding cannot: a host that crashed, lost its link, or suspended without
a stop of the unit. It costs one round trip for each build.

Idle means that no build other than the one being started runs on the
worker. A worker that runs a build is on a host that holds a sleep lock
(§6.4), so the host did not suspend. If such a worker is slow to answer,
it is busy, and a disconnection would stop every build that it runs. A
bound loose enough to survive load would make the stale case wait that
long too. The check is therefore made only where a false positive costs
nothing but a wake. What remains is a host that crashed while it ran a
build: that build, and any build started beside it, wait on the
connection until the kernel gives up, about fifteen minutes, and end
RETRY.

**The master drops a connection that was lost during the attachment.**
When a worker disconnects while the master attaches it, PB registers the
logout only after the attachment returns, and a broker that is already
lost never calls it. The master would keep the dead connection, and each
later login of the worker would fail in the arbitration of the duplicate
connection until the master restarts. destiny-core,
`third_party/buildbot_pb_detach_lost_broker.patch`, makes
`Dispatcher.requestAvatar` detach such a connection and raise
`PBConnectionLost`. The overlay of §15.13 applies the patch.

The worker is a buildbot worker, not a nix remote builder. It has the
evaluation builder and the pipeline builder of each machine (§9.3); the
other builders belong to the master-local worker. It has no
`max_builds`: `WorkerForBuilder.isAvailable` already runs at most one
build of each builder on a worker
(`buildbot/process/workerforbuilder.py:82-92`), and the builders of
different machines run at the same time.

The name of the worker is the machine name of the build host,
`clan-destiny.ci.buildbot-master.worker.host`, which defaults to
`buildHost` of `library/nix/ci/ownership.nix`. The name of its password
generator carries the same name (`buildbotWorkerPassword` in
`library/nix/ci/generators.nix`), so the worker list of the master and
the vars agree. The generator is shared, because the master and the
worker both read the password.

The unit has `OOMPolicy=continue`, so a build that uses all the memory
does not stop the worker: the master then sees a failed build and not a
lost worker. It has `Restart=always` and not `on-failure`, because the
worker exits with status 0 when the master refuses its login.

## 5.2 The master-local worker

`buildbot.worker.local.LocalWorker` runs in the master process. Its name
is the machine name of the master host. It has the builders that must
act from the master host itself: the deployment builder of each machine,
because the key that can activate a system must not be on the build
host, and the builder that reports the attributes that did not evaluate.
It needs no transport, no password and no uid.

A step that runs no command has no worker of its own: `BuildStep.run`
executes in the master process, whichever worker is assigned. A step
that must read the filesystem of the builder therefore runs a command
there, which is why the evaluation is a command on the worker and not a
socket opened by a step (§9.4).

## 5.3 Transport

The master listens. `PbListener.descriptor`, in the master package's
`settings.py`, makes the endpoint:

    c['protocols'] = {'pb': {'port': 'ssl:<pbTLS>:privateKey=<key>:certKey=<chain>'}}

The worker connects. `connectionString`, in `ci/buildbot-worker.nix`,
makes the endpoint, and the generated `.tac` file gives it to
`buildbot_worker.bot.Worker`:

    connection_string = "tls:host=<master>:port=<pbTLS>:trustRoots=<dir>"

`<pbTLS>` is the port `buildbot.master.pbTLS` of the ports table that
destiny-config provides. It is the default of
`clan-destiny.ci.buildbot-master.pbPort` and of
`clan-destiny.ci.buildbot-worker.master.port`. `<master>` is
`clan-destiny.ci.buildbot-worker.master.host`, which destiny-config
sets; the certificate of the master must carry that name. `<dir>` is a
directory that holds one file, `ca.pem`, the certificate of the buildbot
certificate authority (the `pbTlsCaCert` file of the shared generator
`clan-destiny-buildbot-common`). The `.tac` file gives `None` for the
`buildmaster_host` and `port` arguments of `Worker`: with a value there,
the worker ignores `connection_string`.

The listener binds every address, because the tailnet address does not
exist before `tailscaled` authenticates. The firewall opens the port
only on the interfaces of the typed-tags role
`clan-destiny.ci.buildbot-master.interfaceRole`, which is the role of
the tailnet, and on loopback, where the gitolite hook connects (§14).

`c['protocols']['pb']['port']` is not validated
(`buildbot/config/master.py:499-512`) and is passed to
`twisted.application.strports.service`
(`buildbot/worker/protocols/manager/base.py:136`), so any endpoint
descriptor is accepted. The worker side builds its client endpoint with
`clientFromString` (`buildbot_worker/pb.py:852`), so the same syntax
applies.

Three constraints on those two strings, each of which rules out a
descriptor that looks correct:

| Constraint | Why |
|---|---|
| `ssl:`, not `tls:`, on the server | `_TLSServerEndpointParser`, Twisted's `tls:` server parser, takes a PEM directory, not `privateKey=`/`certKey=` (twisted, `src/twisted/internet/endpoints.py:2491-2522`) |
| no `caCertsDir=` on the server | `_parseSSL` has no such parameter (`endpoints.py:1495`); only the client side reads it, in `_parseClientSSLOptions` (`:2087`). With it, the master raises `TypeError` at start |
| `trustRoots=` on the worker | `_parseClientTLS` (twisted, `src/twisted/internet/endpoints.py:2379-2452`) passes `trustRoot=_parseTrustRootPath(trustRoots)` (`:2438`), so that directory is the only trust root of the client and the system store is not consulted; a worker cannot be made to send its password to an impostor master |

Server-side mutual TLS is not used. It cannot be expressed through
`strports`, because a trust root needs
`CertificateOptions(trustRoot=...)`, which forces `verify=True` and
`requireCertificate=True` (`twisted/internet/_sslverify.py:1540-1546`). It
could be added by registering a parser into
`twisted.internet.endpoints._serverParsers` and
`_endpointServerFactories` from `initialize()`, which are plain module
dictionaries read at each call (`endpoints.py:1835`, `:1926`), and it is
not worth it: buildbot never inspects the peer certificate.

`Dispatcher.requestAvatarId` reads only `creds.username` and
`creds.checkPassword` (`buildbot/worker/protocols/manager/pb.py:84-105`),
and `requestAvatar` resolves the perspective from the password-derived
avatar id (`:60-80`), so there is no binding between a certificate and a
worker name. A worker authenticates with its password, whatever it
presents. The port is reachable over the tailnet only, so a client
certificate would add a key to steal and two private Twisted dictionaries
to verify again on every Twisted upgrade, and no identity.

A unix socket endpoint is not used for the PB listener either, although
both ends parse one. `BaseDispatcher.startService` reads
`port.getHost().port` (`buildbot/worker/protocols/manager/base.py:145-150`),
and `twisted.internet.address.UNIXAddress` has only `name`
(`twisted/internet/address.py:97-104`), so a unix listener raises
`AttributeError` at start. The web interface has no such limitation
(§4.1); the master-local worker of §5.2 covers the co-located case with no
transport at all.

TLS needs the `tls` optional dependency of Twisted, which brings
`service-identity`, `pyopenssl` and `idna`. The nixpkgs derivation of
the master appends `twisted.optional-dependencies.tls` to its dependency
list (`pkgs/development/tools/continuous-integration/buildbot/master.nix:116`).
The derivation of the worker does so at the cited nixpkgs revision
(`worker.nix:48`) and does not at the locked one (§2.1), so the overlay,
destiny-core `third_party/buildbot.nix`, appends it to the dependencies
of `buildbot-worker`.

The toolbelt commands of §15.7 issue the certificate authority and the
certificate of the master, with an Ed25519 key. A mutual-TLS handshake
with an Ed25519 authority, server certificate and client certificate
completes under Twisted 26.4.0, pyOpenSSL 26.3.0 and OpenSSL 3.5.8 on
both TLS 1.3 (`TLS_AES_256_GCM_SHA384`) and TLS 1.2
(`ECDHE-ECDSA-AES256-GCM-SHA384`). Nothing in the load path limits the
key type: `TYPE_RSA` and `TYPE_DSA` appear only in the output of
`KeyPair.inspect()` (`_sslverify.py:704-713`) and as the default of
`KeyPair.generate` (`:716`), and the default cipher list is applied with
`set_cipher_list` only (`:1674`), which does not restrict TLS 1.3 suites.

One transformation is necessary. cfssl writes an Ed25519 private key with
the PEM label `-----BEGIN Ed25519 PRIVATE KEY-----`, and `KeyPair.load`
fails on it with
`OpenSSL.SSL.Error [('DECODER routines', '', 'unsupported')]`. The body is
plain PKCS#8, so a change of the label to `PRIVATE KEY` makes it load.
The toolbelt does that change in a shared helper, destiny-core
`library/python/toolbelt/toolbelt/commands/utils/cfssl.py` (§15.7).

## 5.4 What the worker user needs from nix

The worker runs as `buildbot-worker` (§15.1), the default of
`clan-destiny.ci.buildbot-worker.user`. It is not root, and it is not a
trusted nix user, which has four consequences:

| Requirement | Why |
|---|---|
| in `allowed-users` | `authPeer` refuses any user outside `allowed-users` with "user is not allowed to connect to the Nix daemon" (nix, `src/nix/unix/daemon.cc:214-236`) |
| not in `trusted-users`, not in the build users group | `AuthorizationSettings::trustedUsers` documents a trusted user as essentially root (`src/nix/unix/daemon.cc:60-74`), and `authPeer` refuses a member of `build-users-group` outright |
| substituters configured for the whole system | `ClientSettings::apply` filters the substituters of an untrusted client and ignores its restricted settings (`src/libstore/daemon.cc:235-314`) |
| a home that it can write | nix creates its evaluation cache under the cache directory and throws if it cannot (`nix/src/libexpr/eval-cache.cc:78-79`) |

clan-destiny sets `nix.settings.allowed-users = [ "root" ]` in
`library/nix/nixosModules/nix-settings.nix`. That is a definition and
not a `mkDefault`, so it discards the NixOS default of `[ "*" ]`
(nixpkgs, `nixos/modules/config/nix.nix:378-381`). Additions merge:
`library/nix/nixosModules/home-kal.nix` adds one user, and the worker
module adds `buildbot-worker`. Without the addition, every `nix`
invocation by the worker fails, and the failure is loud.

The substituter filter is the quiet one. For an untrusted client,
`--option substituters` is filtered against the daemon's
`trusted-substituters` and `substituters`, and the list that remains can
be empty with only a warning (`daemon.cc:254-281`).
`trusted-public-keys`, `require-sigs`, `secret-key-files`, `builders` and
the sandbox settings are ignored with
`warn("ignoring the client-specified setting ...")` (`:306-309`). A
substituter list given for one invocation that fails that filter would
make every job report `cacheStatus: notBuilt` (§9.1) and build the fleet
again with no visible error. The worker module therefore sets
`nix.settings.substituters` and `nix.settings.trusted-substituters` on
the build host. The list is the cache of the build host's own zone,
`http://<buildCacheOf (zoneOf hostName)>/` (§10.4), and no other:
`cacheStatus` gates no step (§9.1), and the copy asks the receiver what
it lacks instead of reading the substituters of the builder (§10.2). The
cache of another zone would change the evaluation log and nothing else,
and would let the build host substitute over the link to another zone
(§3.3). `buildCacheOf` throws for a zone with no receiver, so the list
cannot be empty, and the worker module does not assert on it. `max-jobs`
and `cores` are honoured, because they travel as protocol fields applied
before the trust check (`daemon.cc:240-245`).

The fetcher cache, the git cache, the tarball cache and the flake
registry are all under `$XDG_CACHE_HOME` too. The home of the account is
`clan-destiny.ci.buildbot-worker.baseDir`, `/var/lib/buildbot-worker`,
created with `createHome`. It is also the work directory of the worker.
The unit sets `HOME` to it and `XDG_CACHE_HOME` to its `.cache`
directory, which the `preStart` of the unit creates. The
`homeMode = "0500"` that
`library/nix/clanServices/remote-builder/default.nix` uses for its builder
account is not used here; it would break flake fetching. The
unprivileged realise step of the deploy agent drops to a different user
and has its own home (§12.5).

`NIX_REMOTE` is not set: `store = auto` already resolves to the daemon
when the socket exists, and an empty value selects the local store.

The worker module also sets what the steps of the pipeline need on the
build host:

- `nix.settings.min-free` and `max-free`, from `minFreeBytes` (20 GiB)
  and `maxFreeBytes` (60 GiB). The fleet-wide collection timer does not
  limit the size of the store between two runs, and a full store makes
  every build fail;
- the `PATH` of the unit: `git`, `nix`, `openssh`, `systemd` for
  `systemd-inhibit` (§6.4), the deploy agent package for
  `reconcile-signatures` (§12.11), and the evaluator package for
  `clan-destiny-eval-jobs` when the evaluator runs on the host (§8);
- `CLAN_DESTINY_DEPLOY_AGENT_CONFIG`, the policy file of the deploy
  agent, for its integrity keys. An assertion refuses a build worker on
  a host without the deploy agent;
- the private halves of two ssh keys, owned by the account: the key
  whose forced command on a cache host is the deploy agent, limited to
  `register-root` and `add-signatures` (§12.3), and the key whose forced
  command on the signer host is the signer (§7.6);
- membership of the `sleep-inhibitors` group, when `inhibitSleep` is
  true, which is the default (§6.4).
