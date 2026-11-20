<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 10. Distribution

This section specifies how a signed closure reaches its zone cache, who
can write there, and what keeps it there until a machine realised it.

The NixOS modules are in clan-destiny:
`library/nix/nixosModules/nix-grpc-store.nix` (the copy link),
`library/nix/nixosModules/ci/harmonia.nix` (the zone cache) and
`library/nix/ci/ownership.nix` (the zones and their receivers). The steps
are in destiny-core, in
`library/python/buildbot/master/clan_destiny/buildbot/master/codebases/clan_destiny/steps/nix/distribute.py`.

## 10.1 The copy

This subsection specifies how a closure is sent to its receiver, and what
the receiver checks on the way in.

Invariants: I-13 (§18).

    nix copy --to 'grpc://<receiver>:<port>?ca-cert=<path>' --substitute-on-destination <toplevel>

The receiver is the zone receiver of §3.4
(`ownership.receiverOfZone`). The master does not compose the store URI.
`nixosModules/ci/buildbot-master.nix` writes the full URI into the `store`
field of each zone row of the ownership table, so only Nix knows the port
(`ports.nixGrpc`), the certificate authority, and the host name of the
receiver. The host name is the one that the known hosts table has for the
receiver machine. The `Copy` step (step name `nix-copy`) gets the URI
from `tables.Ownership.zone_of(<machine>).store`.

The closure is signed at this point (§7.5), and the step runs
**because** it is: the cache status does not condition it (§9.1), and
the signature does (`doStepIf = signed`), because a closure that the
policy of this reference did not sign is one that this step can only
fail on.

`--no-check-sigs` is not passed, and that is deliberate. The signature
check on the destination is the cheapest end-to-end assertion that the
signature occurred. A closure that reaches this step unsigned fails here
with `cannot add path '...' because it lacks a signature by a trusted key`,
raised by `LocalStore::addToStore` (nix, `src/libstore/local-store.cc:1077`),
and does not fail later on a target.

For this to work, the **receivers** must list every signing policy public
key in `nix.settings.trusted-public-keys`, not only the targets. Every
deployable machine lists the same set, the integrity set of §12.4 step 5:
every `live` and `retired` key of every signing policy
(`ownership.integrityTrustedPublicKeys`), plus `cache.nixos.org-1`. A
receiver is a deployable machine, and `nixosModules/ci/deploy-agent.nix`
sets the list from its `integrityKeys` option.
`require-sigs` is read in exactly one place,
`LocalStore::pathInfoIsUntrusted` (`local-store.cc:1064-1067`), reached
from `LocalStore::addToStore` (`:1076`), and it tests against the
`LocalStore::getPublicKeys` of the destination store (`:1056-1062`).

The sender needs no privilege: `queryPathInfo` and `narFromPath` are not
trust gated. The flag could not be obeyed even if it were passed, because
the daemon forces `dontCheckSigs` to false for an untrusted client in
`performOp`, `case WorkerProto::Op::AddMultipleToStore`
(`src/libstore/daemon.cc:539-540`) and `case WorkerProto::Op::AddToStoreNar`
(`:978-979`).

The step has no silence timeout, and it has a deadline. The receiver
substitutes inside one call that prints nothing (§10.2), and a first copy
to the `cdg` receiver takes hours, so the twenty minutes of buildbot
without output would stop exactly the copy that the flag exists for. The
step runs with `timeout=None` and a `maxTime` of `deploy.copyMaxTimeSec`
in the codebase settings, eight hours by default. The option
`clan-destiny.ci.buildbot-master.deploy.copyMaxTimeSec` sets it, and null
keeps the default of the package. That deadline is the only bound on a
copy to a receiver that stays connected, and it has to be: the gRPC
client sets no deadline on a call (nix-grpc-store,
`src/client/store.cc:78-103`). A receiver that disappears in the middle
of the call is found by the HTTP/2 keepalive that the client sets, a ping
every 20 seconds that must be answered within 20 more
(`src/client/store.cc:86-89`, `src/keepalive.hh:8-9`). The call then
fails, and `GrpcStore::retrying` retries it for `restart-grace`, 120
seconds by default, counted from the failure, before the step fails
(`src/client/store.hh:325-359`). A retried `AddMultipleToStore` replays
its NARs from a spool that holds the first 4 GiB of the call, and a NAR
past that cannot be replayed (`:658-663`, `:733`). What the receiver
substituted before the deadline stays valid there, so a retry starts
from it. The copy runs on the build host and holds its sleep lock (§6)
for as long as it runs, which keeps that host awake for those hours. A
step that `maxTime` stops releases the lock.

## 10.2 Substitution on the destination

This subsection specifies where the paths that a closure shares with
nixpkgs come from: the receiver fetches them itself.
`--substitute-on-destination` works through `nix-grpc-store` and is used.

Invariants: I-9 (§18).

`copyPaths` calls `dstStore.queryValidPaths(storePaths, substitute)` and
excludes everything that answers valid from the set that it transfers
(nix, `src/libstore/store-api.cc:1030-1035`). `GrpcStore` overrides
`queryValidPaths` (nix-grpc-store, `src/client/store.hh:282`) and sets the
flag on the request (`src/client/transfer.cc:42-45`); the field is
declared for this purpose (`proto/nix_remote.proto:15-16`). The server
passes it on for a caller with the `write` role or above, and only
queries for a `readOnly` one (`src/daemon/main.cc:383-387`), to a store
that is by default the real nix-daemon over its unix socket
(`:1179-1180`). `RemoteStore` forwards the flag over the worker protocol
(nix, `src/libstore/remote-store.cc:167-178`), and the daemon substitutes
before it answers (`src/libstore/daemon.cc:332-335`).

The base `Store::queryValidPaths` ignores the flag
(`src/libstore/store-api.cc:679`), so this works only because `GrpcStore`
overrides the method and the daemon forwards to a real nix-daemon.

The substituters that apply are those of the receiver. A receiver in
another zone than the build host must reach `cache.nixos.org` over its
own wide-area connection. It must not use a proxy cache in the zone of
the build host as its substituter, because that would move the same
bytes over the same link between the two zones and would defeat the
flag. What crosses between the zones is then only the paths that are
unique to the builds of this fleet.

One consequence shapes §12.4. A path that the receiver already holds is
never transferred, so a signature that the builder added to its own copy
after that does not reach the receiver through the copy. The copy of the
receiver of a nixpkgs path that it substituted for itself carries
`cache.nixos.org-1` and nothing else, and harmonia serves it that way. A
path that the fleet built carries the signature of the signing policy
that copied it to the receiver first: when the push of an owner brings a
shared path in before the push of the administrator does, the copy of
the receiver is signed by the policy of the owner alone, and the later
copy by the administrator of a closure that contains it skips it. A
signing policy signature is therefore present on the paths that this
fleet built, but not necessarily the signature of the policy of the
machine that is deployed. §12.4 is built around that: the signing policy
decision is made on the toplevel, and the integrity of the closure is
checked against one fleet-wide set that every policy is in.

The same rule leaves the copy of a receiver without any signature when
the receiver built the path itself, or when a deployment by hand copied
it there unsigned (§20.1). The copy skips that path too, and the
integrity check then refuses the closure on the receiver and on each
machine of the zone that holds its own unsigned copy. The pipeline
repairs such a copy before the root registration. The `AddSignatures`
step (step name `nix-add-signatures`, `doStepIf = signed`,
`haltOnFailure`) runs `clan-destiny-deploy-agent reconcile-signatures`
on the build host. That command sends the signatures of the whole
closure over ssh to the deploy agent of the receiver, and the agent adds
only the signatures that verify over its own copy, with the
`add-signatures` verb (§12.11). The `maxTime` of the step is
`deploy.addSignaturesMaxTimeSec`, 300 seconds by default.

The substitution occurs inside the `QueryValidPaths` call, so the sender
blocks with no progress report while the receiver downloads (§16.13). The
client sets no deadline for a call, so a long substitution is not cut
off, and the keepalive of §10.1 does not end it either, because a
receiver that substitutes still answers the pings. The client accepts a
message of any size (`src/client/store.cc:82`), and the daemon sends any
size and accepts up to 64 MiB in one message
(`src/daemon/main.cc:1208-1216`), which a NAR, streamed in chunks, does
not approach. §6.3 explains why the idle timeout of the daemon does not
fire during the substitution.

## 10.3 How the gRPC link is secured

This subsection specifies who can write to the store of a receiver, and
with which role.

Invariants: I-13 (§18).

Both ends of the link are in one module,
`nixosModules/nix-grpc-store.nix`, because the common name of the client
certificate is what the access rule of the receiver matches. Its options
are under `clan-destiny.nix-grpc-store`:

| Option | Default | Purpose |
|---|---|---|
| `client.enable` | false | the `grpc://` store scheme on the sender |
| `client.units` | `[ "buildbot-worker" ]` when the host runs the build worker | the units that get the client certificate in their environment |
| `receiver.enable` | false | the copy listener on a cache host |
| `receiver.clientCommonName` | `buildbot-worker` | the common name pattern that gets the `write` role |
| `receiver.idleTimeoutSec` | 300 | how long the daemon stays up with no call in progress (§6.3) |
| `receiver.inhibitSleep` | false | hold a sleep lock while the daemon runs (§6.3) |
| `certificateOwner` | none | the account that reads the private key of this host |
| `interfaceRole` | none | the typed-tags interface role of the tailnet |

destiny-config sets `certificateOwner` and `interfaceRole` on each host
that enables a side of the link.

The link runs over Tailscale, so WireGuard already supplies
confidentiality, integrity and peer authentication, and the tailnet
policy already decides which hosts can open the port (§15.5): it must
let the build host reach the gRPC port of each receiver. Mutual TLS is
nevertheless required, for authorisation and not for encryption.

`Acl::roleFor` (nix-grpc-store, `src/daemon/acl.hh:108-121`) returns
`Role::write` when there are no rules: to a peer with a certificate, and,
when no `--client-ca` is given, to a peer with none. It is `Acl::capped`
that lowers `Role::trusted` to `write`, unless the daemon runs with
`--trust-clients` (`acl.hh:66-70`), which `trustClients` passes
(`nixos/daemon-args.nix:34`). A plaintext daemon with no access rules
therefore grants `write` to any peer that reaches the port: that peer can
add to the store of the receiver any path that a key the receiver trusts
has signed, and make the receiver substitute into its own store.
`Connect`, the raw worker-protocol tunnel to the nix-daemon of the
receiver, stays shut to it, because `NixRemoteService::Connect` gates on
`Role::trusted` (`src/daemon/main.cc:331`). Server-authenticated TLS
alone does not narrow this, because `rules.empty()` still gives `write`
to every peer. The access rule is what limits `write` to the build host.

A narrower role forces mutual TLS: `parseOptions` refuses `--allow`
without `--client-ca` (`src/daemon/options.cc:251-253`), and
`makeServerCredentials` refuses `--client-ca` without `--tls-cert` and
`--tls-key` (`:271`). The upstream NixOS module asserts the same
(`nixos/common.nix:356-357`, `:365-366`).

The minimum role for a copy is `write`. The gates for each RPC:
`StoreInfo` (`main.cc:585`), `QueryValidPaths` (`:376`), `QueryPathInfos`
(`:532`), `QueryMissing` (`:561`) and `FetchNars` (`:991`) are
`readOnly`; `AddMultipleToStore` (`:486`) and `BuildDerivation` (`:937`)
are `write`, and `QueryValidPaths` substitutes only for a `write` caller
(`:383-384`), which `--substitute-on-destination` needs (§10.2). Of the
RPCs of the store service, only `Connect` needs `trusted`, and nothing
on the copy path does.

`write` is also the safer choice independently of the role order.
`NixRemoteService::AddMultipleToStore` forces `repair = NoRepair` and
`checkSigs = CheckSigs` when the role is `write`, "no matter how trusted
the proxy's own uid is" (`main.cc:496-502`).
That is a second guarantee behind `trustClients = false` and behind §10.1.

The module sets one access rule,
`services.nix-grpc-daemon.accessRules = [ { cn = <clientCommonName>; role = "write"; } ]`,
which the daemon gets as

    --allow 'buildbot-worker=write'

`Acl::addRule` splits on the last `=` (`acl.hh:78-85`), the pattern is
matched with `fnmatch`, the first match applies, and no match denies. A
common name that contains a NUL is refused by `Acl::roleFor`, so a name
such as `ci-1\0evil` cannot match `ci-*` (`acl.hh:122-126`).

The receivers set `services.nix-grpc-daemon.roles = [ "scheduler" ]`.
The default of the upstream module, `[ "builder" "scheduler" ]`
(`nixos/common.nix:246-253`), would make each receiver a builder. The
`builder` role adds the account of the daemon to the `trusted-users` of
nix (`:382`), and it lets a `write` client schedule a derivation on the
receiver and build it there with `BuildDerivation`, whose outputs would
enter the store of the receiver with no signature. `parseOptions`
refuses a daemon with neither role (`src/daemon/options.cc:229-231`), so
the receivers keep `scheduler`, the role that runs nothing on its own.
With no builder in the process, `BuildDerivation` returns "not a
builder" (`src/daemon/main.cc:765-767`). No remote builder can join
either, because `SchedulerService::WorkerSession` gates on
`Role::trusted` (`src/daemon/coordinator.cc:319`), so
`Dispatcher::onWant` answers every derivation of a `Schedule` call as
unplaceable (`src/daemon/dispatcher.cc:548-556`); §16.33 records what
such a call can still hold.

`services.nix-grpc-daemon.trustClients` stays `false`, for the same
account: it adds the account to `trusted-users` whatever the roles
(`nixos/common.nix:382`). With access rules it changes no role, because
the role of a matching rule is returned as written. With an empty rule
list it would give `trusted` to every authenticated client.

`services.nix-grpc-daemon.listen` is `[::]:<ports.nixGrpc>` and not the
Tailscale address. With `idleTimeout` set, as the module sets it (§6.3),
the listener is a systemd socket unit (`nixos/server.nix:13`, `:34-38`),
which would fail to bind before `tailscaled` brought the address up. The
firewall opens the port on the tailnet interfaces only, with
`typed-tags.repeatForInterfaces`
(`library/nix/nixosModules/typed-tags.nix`) over
`interfacesByRole.<interfaceRole>`. A unix socket is supported
(`main.cc:1104`, `:1126-1129`) but has no use across hosts.

### Certificates for the gRPC link

The gRPC link has its own certificate authority, separate from the
buildbot authority of §5.3 and from every other authority of the clan.
`--client-ca` is a grant to a whole authority: anything that the
authority signs can present a common name and match an `--allow`
pattern, so a shared authority would let a certificate that was issued
for another purpose write to the receivers.

The algorithm is **ECDSA P-256**, not Ed25519. nix-grpc-store uses the
`SslCredentials` of gRPC on the client and `TlsServerCredentials` on the
daemon (`src/client/store.cc:47,124`, `src/daemon/options.cc:282-294`),
that is, the BoringSSL that gRPC bundles; OpenSSL appears only for PEM
and X.509 parsing (`src/client/channel.cc:40-57`). Ed25519 certificates
are exercised nowhere in that tree: every test uses `rsa:2048`
(`tests/nixos-test.nix:161`, `tests/farm.nix:32`, `tests/k3s.nix:39`),
and the Helm chart of the project specifies
`{algorithm: ECDSA, size: 256}`
(`deploy/helm/nix-grpc-farm/templates/certificates.yaml:28`). ECDSA also
needs no PEM label rewrite, unlike §5.3.

The certificates are clan vars, in two generators (§15.8). Both have
persisted prompts and no script: an operator command writes the files.

| Generator | Shared | Files |
|---|---|---|
| `clan-destiny-nix-grpc-store-common` | yes | `tlsCaCert` (public) |
| `clan-destiny-nix-grpc-store` | no | `tlsCert` (public), `tlsKey` (`owner = <certificateOwner>`, `mode = "0400"`) |

On the sender, `certificateOwner` is the account of the build worker.
The module gives the paths of the certificate and of the key to nix
through `NIX_GRPC_CLIENT_CERT` and `NIX_GRPC_CLIENT_KEY`
(`src/client/store.cc:61-62`), in the environment of each unit of
`client.units`. Both variables must be set or the store throws (`:56`),
and the certificate is parsed and its expiry is checked first
(`src/client/channel.cc:40-57`), so a failure is a clear error and not a
handshake error. The receivers use the same generator for their server
certificate, with `certificateOwner` set to the account of the daemon
(`services.nix-grpc-daemon.tls.certFile`, `keyFile`, and `clientCaFile`
for the authority).

The names are also accepted as store URI parameters (`client-cert`,
`client-key`, `ca-cert`). The client certificate and key are in the
environment, so the URI names no secret path. The authority is in the
URI, as `ca-cert=<path>`: the module exposes the path as
`config.lib.clan-destiny.nix-grpc-store.caCertPath`, and the master
module reads it when it writes the zone rows (§10.1). Two consequences
follow. The master module asserts that its host declares the generator
of the authority. And nothing on the sender refers to that path, because
the master sends the URI to the worker, so the client side adds the file
to `system.extraDependencies`.

### The plugin ABI

The `grpc://` scheme is provided by a client plugin that is loaded
through `nix.settings.plugin-files` (`nixos/client.nix:50`). A dispatcher
calls `dlopen` on the build for the soversion that matches the
`libnixstore.so.N` already mapped into the process, and on no match it
warns and leaves the scheme unregistered
(`src/client/plugin-loader.cc:73-80`). The failure is then an "unknown
store scheme" error that does not give the cause, and the warning is
easily lost in a build log.

Two mitigations. `programs.nix-grpc-store.packageSet` defaults to a
`callPackage` over `config.nix.package.libs` (`nixos/client.nix:19-22`),
so the plugin follows `nix.package` automatically; the module keeps that
default and does not pin a package. The daemon is a process of its own
and loads no plugin, so it has no such ABI to match:
`services.nix-grpc-daemon.package` is built over `pkgs.nix.libs`
(`nixos/common.nix:19-20`). And the copy step runs

    nix store info --store 'grpc://<receiver>:<port>?ca-cert=<path>'

before the copy. That needs only the `readOnly` role, so a mismatch, or a
receiver that does not answer, is a named failure at the start of the
step: the step fails with a `probe` log that says that the store is
unavailable.

## 10.4 harmonia

This subsection specifies how a receiver serves its zone, and that it
holds no key: an assertion in `nixosModules/ci/harmonia.nix` refuses a
zone cache with a signing key.

Invariants: I-14 (§18).

harmonia serves the live store of the receiver. There is no second copy
of the data and no upload step.

The NixOS module options are `services.harmonia-dev.cache` and
`services.harmonia-dev.gc`, from the module of the harmonia flake, not
`services.harmonia`; the latter name belongs to the older module in
nixpkgs. The zone cache is enabled with
`clan-destiny.ci.harmonia.enable`.

**harmonia runs with no signing key.** `Config::sign_key_paths` is
optional (harmonia, `harmonia-cache/src/config.rs:124-126`), and the
signature of the builder is already present and is forwarded:
`build_narinfo` does `info.info.signatures.insert(sk.sign(&fingerprint))`
under the comment "Sign with the cache's secret keys and add to the
signatures set" (`harmonia-store-nar-info/src/lib.rs:60-69`), and the
serialisation emits every signature as repeated `Sig:` lines
(`:128-130`). Without the key nothing is lost, and there is one
signature authority in the clan, nothing to steal on a receiver, and no
reason for any machine to trust a receiver. The assertion tests
`signKeyPaths`, `signKeyPath`, and `sign_key_path` and `sign_key_paths`
in the settings.

The unit is socket activated with `PrivateNetwork = true`,
`RestrictAddressFamilies = [ "AF_UNIX" ]` and `IPAddressDeny = any`
(`nix/module.nix:208-210`), so it can only serve on the inherited file
descriptor. `bind` is therefore a unix socket, and nginx proxies to it.
Socket activation also has priority over `bind` inside harmonia itself
(`harmonia-cache/src/main.rs:236-263`), so the process serves on the
descriptor that it inherits and never opens the path.

The socket is `/run/harmonia-cache.sock`, and not a path under
`/run/harmonia/`. The upstream module derives the `ListenStream` of the
socket unit from `bind` (`nix/module.nix:149-153`) while the **service**
unit sets `RuntimeDirectory = "harmonia"` (`:185`), and systemd removes a
`RuntimeDirectory` when the unit stops and creates it again on the next
start. `RuntimeDirectoryPreserve` defaults to `no`, which the manual
says covers an automatic restart as well as a stop (systemd.exec(5),
systemd 261), and the service carries `Restart = "on-failure"` and
`WatchdogSec = 15` (`:173-175`), so it does restart. A socket under
`/run/harmonia` is therefore unlinked by the service while the socket
unit still listens on its descriptor: the listener survives, the path
does not, and every client after that is refused by a unit that systemd
reports as running. Upstream leaves this to the deployment: its `bind`
default is `[::]:5000`, so its own socket unit never puts a file in that
directory, and that unit declares no runtime directory of its own
(`:146-154`). Nothing owns `/run` itself, so a socket placed directly
there is created and removed by the socket unit alone, and no restart of
the service can reach it.

The mode of the socket is then the whole of the local access control,
because no directory in the path narrows it: the socket unit sets
`SocketMode = "0660"` and `SocketGroup` to the group of nginx. systemd
creates the descriptor as root and before the service starts, so the
`DynamicUser = true` of the service does not reach it, and nginx needs
nothing but membership of its own group.

The nginx virtual host listens on port 80 of each address of
`clan-destiny.ci.harmonia.listenAddresses`, and proxies `/` to the
socket. It passes `Accept-Encoding` through unchanged
(`proxy_set_header Accept-Encoding $http_accept_encoding`), because zstd
is applied as a transparent `Content-Encoding` while narinfos always
declare `Compression: none` (`harmonia-store-nar-info/src/lib.rs:77,106`).
It does not apply `gzip` over a body that is already compressed
(`gzip off`), and it sets `proxy_buffering off`, so that range requests
and NAR streams are not spooled to disk. NARs are generated on demand,
and the virtual host caches nothing.

Every deployable machine lists the harmonia of its own zone in
`nix.settings.substituters` and `nix.settings.trusted-substituters`,
except the receiver itself, whose store is that cache, and lists the
integrity set in `nix.settings.trusted-public-keys` (§7.8, §12.4
step 5). The deploy agent names the zone cache explicitly as well
(`clan-destiny.ci.deploy-agent.substituters`), for the reason in §12.4,
and a receiver names none for itself.

**The name of a zone cache is a function of the zone.**
`ownership.buildCacheOf <zone>` (`library/nix/ci/ownership.nix`) gives
`build-cache-<z>.<tailnetDomain>`, where `<z>` is the zone of the
receiver of that zone, and `tailnetDomain` is
`destiny-config.lib.tailnetDomain`. Every reader of the name calls it:

| Reader | Name |
|---|---|
| `nixosModules/ci/harmonia.nix`, on a receiver | the nginx virtual host, `buildCacheOf (zoneOf hostName)` |
| `nixosModules/ci/buildbot-worker.nix`, on the build host | `http://<name>/` for `buildCacheOf (zoneOf hostName)`, as the system `substituters` and `trusted-substituters` |
| `nixosModules/ci/deploy-agent.nix`, on a target | `http://<name>/` for `buildCacheOf (zoneOf hostName)`, unless the target is the receiver |

The build host reads the cache of its own zone only. A closure that the
build host no longer has comes from that cache, from the upstream cache,
or from a build, and never over the link to another zone. The caches are
set for the whole system, because the daemon filters the substituters
that an untrusted client gives on a command.

The name is a function and not an option, because the `Host` header of
each client must match the `server_name` of the virtual host. Two values
that are set in two places can disagree, and nginx then answers the
request with the default server of that address and port, not with the
zone cache.

The name carries the zone of the receiver, not the zone in the argument.
`cfr` and `cfr2` have no receiver of their own (§3.4), so their machines
use `build-cache-cdg`. A receiver has one virtual host and one DNS name.
The name carries a zone and not a host, so the substituters do not change
when a receiver moves to another host of its zone.

The domain is the tailnet domain, because the virtual host listens on the
tailnet addresses of the receiver only (`ci.harmonia.listenAddresses`,
§15.16). A name in another domain would resolve to an address on which
the virtual host does not listen. destiny-config provides the DNS record
of each name (§15.4).

A zone with no receiver has no zone cache, and `buildCacheOf` throws with
the name of the zone. The zone cache asserts that its host is a receiver
(`ownership.isReceiver`), because no machine reads a cache on a host that
is not one.

## 10.5 Garbage collection

This subsection specifies what keeps a closure from being collected
between its evaluation and the realise of a machine.

Invariants: L-5, I-10 (§18).

harmonia serves the live store, so **the garbage collection policy of a
receiver is the retention policy of its cache**. This is the opposite
trade-off from a cache with its own storage, and it is why this section
is normative.

`nix.gc.automatic` is true by default in the fleet, with
`--delete-older-than 31d` (`library/nix/nixosModules/nix-settings.nix`).
That flag deletes the profile generations older than the period and then
collects **every** dead path, whatever its age: the period applies to
generations, not to paths. A path is safe from a collection because
something roots it, and for no other reason.

A receiver sets `nix.gc.automatic = false` and lets
`services.harmonia-dev.gc` collect instead (`nixosModules/ci/harmonia.nix`).
Two collectors on one store are not a doubled policy but a
contradiction: each applies its own retention period to the same paths,
so the shorter one always wins. The harmonia module is the one that
keeps the roots of the cache, so it is the one that stays.

The options of the collector are under `clan-destiny.ci.harmonia.gc`:

| Option | Default |
|---|---|
| `ensureFree` | `"15%"` |
| `keepRecent` | `"1d"` |
| `deleteOlderThan` | `"31d"` |
| `dates` | `"03:15"` |

What the collector of harmonia does (harmonia, `harmonia-store-gc/`):

- `ensureFree` is the condition to delete anything. A run first prunes
  the profile generations older than `deleteOlderThan`, then compares
  the free space of the filesystem of the store with `ensureFree`. When
  at least that much is free, it stops there and deletes no path
  (`src/bin/harmonia-gc.rs`, the `max_freed` computation). When less is
  free, it deletes dead paths until that much is. With
  `ensureFree = "15%"`, a receiver therefore keeps every unrooted path
  until its disk is short, which is what a cache wants: the timer only
  decides how quickly a shortage is found. The roots decide what
  survives one;
- `keepRecent` treats a path as a root when its registration time is
  within the period (`src/gc.rs:325-336`). A registration time is the one
  that its first store gave it, and a copy carries it across: the path
  info of the worker protocol includes it, `AddMultipleToStore` reads it,
  and `LocalStore` keeps any value that is not zero (nix,
  `src/libstore/local-store.cc:743`). A path that the build host
  registered a week ago and copied in now is a week old to this
  collector. The period therefore protects what the receiver substituted
  for itself, and nothing that a copy brought;
- the roots are every symlink under `<stateDir>/gcroots` and
  `<stateDir>/profiles`, walked recursively, plus the temporary roots of
  running processes and the runtime roots that it scans
  (`src/roots.rs:39-41`). A collection that already runs learns of a new
  temporary root through its socket, as the collector of nix does
  (`src/gc_socket.rs`). `gcRootsDirs` adds directories outside those. The
  directory of the agent is under `gcroots`, so the entry is redundant,
  and the module sets it to `clan-destiny.ci.deploy-agent.gcRootsDir`
  anyway, so that a `gcRootsDir` moved elsewhere is still scanned.

There are three classes of root.

### 1. Evaluation roots

On the build host, `--gc-roots-dir` registers an indirect permanent root
for each `.drv`, not for the outputs (nix-eval-jobs,
`src/worker.cc:212-227`).

The directory is for each commit,
`/var/lib/clan-evaluator/gcroots/<commit>/`, owned by the evaluator, and
it outlives the run: the pipeline of a machine can build hours after its
record, and the build host collects garbage whenever its free space runs
low (§9.1).

The evaluator removes the roots of a commit together with its record
(§8.6), after every run, when the answer is complete
(`evaluate.prune_gc_roots`). No buildbot step does, because the step
runs as the account of the worker and cannot unlink inside the
`StateDirectory` of the evaluator. A run that recorded nothing leaves no
roots after that pruning. A directory that cannot be removed is logged
and tried again after the next run, and does not fail the evaluation.
There is no `tmpfiles` age on the directory: the roots of a commit live
exactly as long as its record.

The derivations therefore stay rooted from the evaluation until the
record goes, and there is no unrooted period between the evaluation and
`nix build --out-link`, which roots the outputs from then on.

The path is not under `/nix/var/nix/gcroots/per-user/<user>/`. That
hierarchy is not created for each user and is not necessary:
`LocalStore` creates only `gcroots/per-user` and `profiles/per-user`,
owned by root with mode 0755 (nix, `src/libstore/local-store.cc:157-165`),
and this nix version has no RPC that creates subdirectories for a user.
`addPermRoot` creates the user-facing symlink wherever it is told, as
long as it is outside the store
(`src/libstore/indirect-root-store.cc:23-28`), and registers the real
root in `/nix/var/nix/gcroots/auto/<hash>`, written by the daemon
(`src/libstore/gc.cc:47-50`).

### 2. Build roots

On the build host, `nix build --out-link` is used with the link
`out-links/result` under the build directory (`OUT_LINK`, in
`factories/machine.py`), which roots the outputs for the duration of the
build and of the steps that follow it. The `DropOutLinks` step removes
the `out-links` directory after the root registration. It runs also
after a failure (§9.5). Nothing permanent is kept: the copy and the
receiver root are what preserve the result.

### 3. Receiver roots

On each receiver, at

    /nix/var/nix/gcroots/clan-destiny/<machine>/<generation>

This is mandatory, not an optimisation. A copied closure is valid and
**unrooted**: the gRPC daemon opens a nix-daemon connection for each
`AddMultipleToStore` call (nix-grpc-store, `src/daemon/main.cc:177-181`,
`:487`), and the temporary roots that the connection held end with the
call. The daemon keeps the paths of a caller rooted past the call only
for a session that the caller names in `x-nix-session` metadata, on a
connection that is closed an hour after the last call of the session
(`holdForSession`, `:288-298`, `src/daemon/session-roots.hh:2-3,30`); the
client names one on its build calls (`src/client/build.cc:68`) and not on
a copy. The client cannot root anything there either:
`GrpcStore::collectGarbage` refuses client-side garbage collection
(`src/client/store.hh:256`), and `GrpcStore::addTempRoots` is a no-op
(`:775`) in the builds against a nix that has `Store::addTempRoots`, as
`GrpcStore::addTempRoot` is (`:777`) in those against an older nix with
`substituter.hh`. A collection under disk pressure therefore deletes a
copied closure that no root names.

The root is created by the `register-root` verb of the deploy agent
(§12.7) and not by the copy step. The `RegisterRoot` step (step name
`nix-register-root`, `doStepIf = signed`, `haltOnFailure`) sends one
JSON request over ssh from the build host to the agent of the receiver,
with a `maxTime` of `deploy.registerRootMaxTimeSec`, 300 seconds by
default. The builder has no account on the receiver, and its gRPC role
reaches no permanent root: `write` is the role that a copy needs
(§10.3), the temporary roots of a session end with the session, and the
raw worker-protocol tunnel that would carry `Op::AddIndirectRoot` needs
`trusted`. To root over the nix-daemon of the receiver as the buildbot
user would need an account for it on the receiver, and `performOp`,
`case WorkerProto::Op::AddPermRoot` additionally requires a trusted
client, "you are not privileged to create perm roots" (nix,
`src/libstore/daemon.cc:730-733`), which would give the master
root-equivalence on a second host and defeat §3.6.

The agent makes the root with
`nix-store --option substituters "" --realise --add-root <link> <toplevel>`,
as root (`deploy_agent/gcroots.py`, `add_root`). nix registers a
temporary root before it writes the link, so a collection already in
progress obeys it (§12.7), and with no substituter a path that is not
valid fails and is not fetched. The link is a direct root in `gcroots`:
`LocalStore::findRootsNoTemp` starts at that directory (nix,
`src/libstore/gc.cc:307-311`) and `LocalStore::findRoots` walks it
recursively, following symlinks (`gc.cc:249-253`), and so does the
collector of harmonia.

`<generation>` counts the distinct closures of a machine. The agent
keeps the newest `generationsKept` and removes the others, as root, so
the count is bounded by the side that owns the policy and not by the
caller. A target keeps the closure that it runs, and its rollbacks, in
its own store, so a receiver root only has to last from the copy to the
realise of the target. Two is the least that covers a deployment that
still realises the previous closure when the next one is copied; the
default of three leaves one more, and the option accepts 2 to 64. A
closure that is copied again while an older slot pins it gets the newest
slot, and the older link is removed after the new one is made (§12.7).
The agent holds a lock on the directory of the machine while it does
this, because two pipelines can register a root for one machine at the
same time.

Both halves of retention are bounded here. The roots above are bounded,
and each receiver runs `services.harmonia-dev.gc` with
`automatic = true`, `ensureFree`, `keepRecent` and `gcRootsDirs` covering
`/nix/var/nix/gcroots/clan-destiny`, as the only collector on that host.
A machine that leaves the zone of a receiver leaves its directory
behind, rooted; an administrator removes that directory with `rm -r`.
