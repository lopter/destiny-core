<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 15. Allocations

This section lists what the configuration consists of outside the
services themselves: accounts, groups, ports, names, network policy,
certificates, clan vars, module registrations, and the commands that an
operator runs once.

Each subsection states two things:

- what clan-destiny and destiny-core implement;
- what destiny-config, the private configuration input of clan-destiny,
  must provide for it. The text gives the function and the option or
  attribute that the public modules read. It gives no value: the ids, the
  port numbers, the DNS names, the tailnet policy and the hardware
  addresses are those of a deployment.

Invariants: K-4, K-5, K-7 (§18).

## 15.1 Users and groups

### Accounts

Each module pins the uid and the gid of its account with `lib.mkForce`,
from `config.lib.clan-destiny.usergroups`, under its own `enable`. Thus
an account exists on the hosts that use it and on no other host, and its
ids are the same on every host.

| Account | Declared by | Purpose |
|---|---|---|
| `buildbot-master` | `nixosModules/ci/buildbot-master.nix` | the master (§4). Home `/var/lib/buildbot-master` |
| `buildbot-worker` | `nixosModules/ci/buildbot-worker.nix` | the worker of §5. Home `/var/lib/buildbot-worker`, which is `baseDir` |
| `clan-destiny-deploy` | `nixosModules/ci/deploy-agent.nix` | the unprivileged realise step of §12.4. Home `/var/cache/clan-destiny-deploy`, which a tmpfiles rule creates with mode 0700 |
| `clan-evaluator` | `nixosModules/ci/clan-evaluator.nix` | §8.4. No home |
| `clan-signer` | `nixosModules/ci/clan-signer.nix` | §7.6. One account for every signing policy, on the signer host only |
| `clan-signer-store` | `nixosModules/ci/clan-signer-store.nix` | §7.7. The account through which the signer reaches the store and the record store of the build host, on the build host only |
| `nix-grpc-daemon` | the upstream nix-grpc-store server module | the gRPC daemon of §10.3, on the receivers |

The upstream nix-grpc-store server module creates `nix-grpc-daemon` and
hardcodes its name, so no module of clan-destiny creates it.
destiny-config pins its uid and gid on the hosts where
`services.nix-grpc-daemon.enable` is true.

An account name must be shorter than 32 characters, and nixpkgs aborts
the evaluation otherwise (`users.users.<name>.name`,
`nixos/modules/config/users-groups.nix:149`). No account here is derived
from a login or a machine name, so none of them can reach that limit.

`clan-signer`, `clan-signer-store` and `clan-evaluator` have no home.
Each is a system user with no home declared, so its home is
`/var/empty`. Without a home, nothing that runs as the account can add an
`authorized_keys` file and so give itself a key without a forced command.
The forced command of `clan-signer` sets `GIT_CONFIG_NOSYSTEM=1` and
`GIT_CONFIG_GLOBAL=/dev/null`, so git reads no configuration file of the
host (§7.6).

`clan-signer` and `clan-signer-store` have a real shell, `pkgs.bash`,
because sshd runs a forced command through the shell of the account and
the NixOS default shell refuses every session (§7.6). `buildbot-master`
and `buildbot-worker` have the same shell.

### Groups

Six groups have no account of their own, and `buildbot-master` is the
primary group of its account.

| Group | Members | Declared by | Purpose |
|---|---|---|---|
| `sleep-inhibitors` | `buildbot-worker`, `clan-evaluator` | `nixosModules/sleep-inhibitors.nix` | the polkit grant of §6.4 |
| `clan-destiny-ci` | `clan-evaluator` and `clan-signer-store` on the build host; `clan-signer` on the signer host | `nixosModules/ci/git-credential.nix` | reads the record store of the evaluator (§8.6) and the read-only git credential (§8.5) |
| `buildbot-login` | its `members` list | `nixosModules/ci/buildbot-master.nix` | the PAM allowlist of §4.4.3, and the `login` role of §4.5.3 |
| `buildbot-admin` | its `members` list | `nixosModules/ci/buildbot-master.nix` | the `admin` role of §4.5.3 |
| `buildbot-change-source` | the gitolite account | `nixosModules/ci/buildbot-master.nix` | reads the change-source password, which the master owns, from the hook of the git server on the same host (§14.1) |
| `buildbot-master` | `nginx` | `nixosModules/ci/buildbot-master.nix` | traverses `/run/buildbot-master` to reach the web socket (§4.1) |
| `clan-destiny-faillock` | the account of each `clan-destiny.pam.passwordServices` entry of the host. For the web interface it is the nginx account | `nixosModules/pam.nix` | writes the pam_faillock tally of the host, in the setgid directory `/run/clan-destiny-faillock` (§4.4.3) |

The declaring module sets
`users.groups.<name>.gid = lib.mkForce usergroups.groups.<name>.gid`
under its own `enable`, so a group exists on the hosts that use it and on
no other host. A member that is a service account joins through the
`extraGroups` of that account. NixOS creates no group from an
`extraGroups` entry (`users-groups.nix:541` only collects the members of
a group that is declared). A group that is named there and declared
nowhere is thus absent, with no error. For `sleep-inhibitors`, the
symptom is an inhibitor that is refused for no visible reason.

The group names are options with these defaults:
`clan-destiny.sleep-inhibitors.group`,
`clan-destiny.ci.git-credential.group`,
`clan-destiny.ci.buildbot-master.loginGroup`, `adminGroup` and
`changeSourceGroup` (read-only), and
`clan-destiny.pam.faillock.group` (read-only). `clan-destiny.ci.clan-evaluator.signerGroup`,
the group of the record store, defaults to the group of the git
credential.

The two buildbot role groups list people. The master module reads the
members of each from `usergroups.users.<group>.members` and declares the
group with that list. A member must also be an account on the master
host: a login that `clan-destiny.usergroups.createNormalUsers` does not
create there is a member of no group, and PAM refuses it without a
reason. The master module asserts this and names the missing logins.

Only these two groups carry a buildbot role.
`RolesFromGroups(groupPrefix="buildbot-")` reads both. They map one to
one onto the groups of an identity provider (§4.4.5).

No signer account is in `sleep-inhibitors`, and `nix-grpc-daemon` is not
either (§6.3). The long `nix-eval-jobs` process belongs to the evaluator,
the signer host does not suspend, and the step that asks for a signature
keeps the build host awake (§6.4).

`clan-destiny-ci` is one group for two resources. Every continuous
integration account can read both resources, and none can write them. On
the signer host the group reaches only the git credential, because there
is no record store there. The group carries no buildbot role, so its
name does not start with `buildbot-`.

There is no group for each machine owner. A role matcher reads the
ownership from the table of §15.2 (§4.5.3), so no group membership must
agree with the table. The length of a group name is not the reason:
nixpkgs checks the length of the primary group of a user,
`users.users.<name>.group`
(`nixos/modules/config/users-groups.nix:212`), and of a user name
(`:149`), and declares `users.groups.<name>.name` with no length check
(`:509`).

`nginx` is a member of `buildbot-master` to reach the web socket. The
secrets of the master have mode 0400, so the membership gives nothing
else (§4.1).

`nixosModules/pam.nix` declares `clan-destiny-faillock` when a host has
at least one `passwordServices` entry. The master module adds the entry
of its PAM service, `pamService`, with the nginx account, the `nginx`
unit and `requireGroup = loginGroup`. All the password services of a
host share one tally, and each host has its own. pam_faillock creates a
tally file with mode 0660 and cannot give it to the user that it counts,
so the directory is setgid, mode 2770, and each account that runs a
service is a member of its group.

### What destiny-config provides

`config.lib.clan-destiny.usergroups`, the identity table of the fleet,
with:

- `users.<name>.uid` and `users.<name>.gid` for `buildbot-master`,
  `buildbot-worker`, `clan-destiny-deploy`, `clan-evaluator`,
  `clan-signer`, `clan-signer-store` and `nix-grpc-daemon`;
- `groups.<name>.gid` for `sleep-inhibitors`, `clan-destiny-ci`,
  `buildbot-login`, `buildbot-admin`, `buildbot-change-source` and
  `clan-destiny-faillock`;
- `users.<name>.members`, a list of logins, for `buildbot-login` and
  `buildbot-admin`;
- the pin of the uid and the gid of `nix-grpc-daemon` on the hosts that
  run the daemon;
- the accounts of the members of the two role groups on the master host,
  through `clan-destiny.usergroups.createNormalUsers`.

An id must not be an id that another account used before on a host:
files that remain on disk under that id would change owner.

## 15.2 The machine ownership table

The ownership table is fleet data in clan-destiny. Its rows are the role
settings of the clan service `clan-destiny/ownership`
(`library/nix/clanServices/ownership/default.nix`), and
`library/nix/ci/ownership.nix` builds the table from them at the flake
level.

`clan-destiny.usergroups.createNormalUsers`
(`library/nix/nixosModules/usergroups.nix`) is account provisioning, not
ownership.

### The rows

The service has one role, `machine`, with three settings. Each setting is
`nullOr` and defaults to null, so an unset setting gives a diagnostic and
not a module system error:

| Setting | Meaning |
|---|---|
| `owner` | the login of the owner of the machine, or null for a shared machine. The type is `strMatching "[a-z_][a-z0-9_-]{0,30}"`, because the value becomes a policy name, a key name, a generator name and a reference prefix |
| `acceptedSigningPolicies` | the signing policies whose closures this machine activates. Null derives the value: the policy of the owner and `admin` for an owned machine, `admin` alone for a shared machine |
| `system` | the nix system double that the closure of the machine is built for. It must be set to the `nixpkgs.hostPlatform` of the machine: nothing else records it, and a wrong value is not detected |

The rows are in the `ownership` instance of
`inventory.instances` in `library/nix/clan/flake-module.nix`, under
`roles.machine.machines.<name>.settings`. Every machine of the clan
takes the role, the darwin machine included. A machine that is not a
deploy target still needs a row, because the buildbot master describes
the whole fleet and the vars gate reads the generators of every machine.

In the inventory, each row sets only `system`. No machine has an owner,
so every machine is a shared machine and accepts only the `admin`
policy. The `user-<login>` policies exist in the shape of the table, so
that an owner can be added without a redesign. No such policy has a key
until a deployable machine accepts it.

### Where the table lives

Every reader of the table reads `self.lib.ci.ownership`
(`flake.lib.ci`, defined in `library/nix/flake-module.nix` from
`library/nix/ci/default.nix`). The table is fleet data: hosts other than
the machine of a row read the row, and no row depends on the
configuration of the host that reads it. Thus the table is built one
time at the flake level and not one time for each machine evaluation.
`flake.lib.backups` has the same shape.

The rows are read through `flake.lib.inventory`
(`library/nix/inventory.nix`), never from a NixOS option:
`oneInstanceOf` resolves the only instance of the service, and
`settingsByMachine` evaluates the settings of each machine against the
role interface, so the interface defaults apply and the tags are
expanded. `instanceRoles`, `instancesOf`, `machinesOf`, `settingsOf` and
`oneMachineOf` are in the same file, and `library/nix/backups.nix` uses
them too. `serviceOf` in that file is the only reader of
`self.clan._services` in clan-destiny. That attribute is internal to
clan-core, so a rename there changes one place. The raw `clan.inventory`
is the wrong source: its role settings are unevaluated deferred modules,
and its role `machines` stay empty until the tags resolve.

A reader finds an instance by its module, not by its name:
`instancesOf { moduleName }` returns the roles of every instance of a
service, and `oneInstanceOf` returns the roles of the only instance. It
throws, with the count, when the service has no instance or more than
one. The ownership table reads its instance this way, and
`builderSystems` reads every `remote-builder` instance. An instance name
is a label, and a reader that spelled it would break on a rename.

The clan service emits **no module of any class**. It declares the role
interface and nothing else. The interface gives the type of each
setting, its documentation where a person sets it, and the validation
that the `clan` command line runs on an instance before an evaluation. A
`perInstance` module that copied the rows into a NixOS option would make
every machine derive again fleet data that its own configuration cannot
change.

### The values that are one per clan

These are constants in `library/nix/ci/ownership.nix`, not options:

| Constant | Meaning |
|---|---|
| `repository` | the git URL of clan-destiny, `git+ssh://gitolite@gitolite.kalessin.fr/clan-destiny`. There is one value, because the signer resolves a reference against it and the master matches an incoming change on it, and the two compare it as a string. It stays in the URL form: the signer also uses it as a flake reference, and a flake reference reads the scp-like `user@host:path` form as a local path |
| `adminBranch` | the branch of the `admin` signing policy, `wip` (§14.3). The clan vars are generated on this branch |
| `buildHost` | the host that evaluates and builds, `wks-sfo-wintermute`. The cross-check of §3.5 reads what this host declares on the `remote-builder` server role, not what another builder declares |
| `buildableSystems` | the system doubles that this clan builds, `[ "x86_64-linux" ]` (§3.5) |
| `unbuiltMachines` | the machines that are not built, written to record the decision (§3.5) |
| `zoneReceivers` | the cache host of each zone (§3.4) |
| `zoneByMachine` | the zone of a machine whose name has no zone in it (§3.4). It has priority over the name |
| `policyKeyVersions` | for each signing policy, the versions of its key, oldest first. Each entry is `{ version; state; }`, and `state` is `live`, `retired` or `revoked` (§7.8–§7.10). The accepted-key table of a target, the `keyNames` of the master and the `secretKeyPaths` of the signer all read it, and nothing sorts it, so all three have the same order. It is empty: every policy has `defaultKeyVersions` |
| `defaultKeyVersions` | `[ { version = 1; state = "live"; } ]`, for a policy that `policyKeyVersions` does not name |

`adminPolicy`, `"admin"`, and the prefix of a personal policy, `"user-"`,
are constants of the same file.

Each constant has one value for the whole clan, hosts other than the
host that the value is about read it, and no constant is computed from
the configuration of a machine. A NixOS option would make each of them
look like a per-machine setting, and one place would set it in any case.

### What stays in the module system

`nixosModules/ci/ownership-assertions.nix` declares no option and derives
nothing. It turns `self.lib.ci.ownership.diagnostics` into assertions and
warnings. An assertion names the machine that it fails on and stops the
build of that machine. A `throw` at the flake level stops every
evaluation and names no machine. One check needs the
`networking.hostName` of the evaluating machine: that this host has a
row. The other checks are fleet-wide, and each machine reports them.

The assertions:

- each row names a machine of `clan.inventory.machines`
  (`unknownMachines`);
- the evaluating host has a row;
- each buildable machine resolves to a cache host
  (`machinesWithNoReceiver`);
- each row sets `system` (`machinesWithNoSystem`);
- the build host declares each system of `buildableSystems`
  (`unproducibleSystems`);
- `policyKeyVersions` is well formed: each version is written one time
  for a policy, and each state is one of the three
  (`malformedKeyVersions`). A version thus cannot be revoked in one entry
  and live in another;
- each signed policy has a live key (`policiesWithNoLiveKey`).

The warnings:

- a machine that is not built and is not in `unbuiltMachines`
  (`unacknowledgedMachines`);
- a policy that reaches no deployable machine (`emptyPolicies`);
- an entry of `policyKeyVersions` that names a policy that no machine
  accepts (`unknownKeyPolicies`).

`diagnostics` also carries `builderSystems`: the union of `systems` over
the rows of `buildHost` in the server role of every `remote-builder`
instance, read through the same resolved inventory view. Only the
cross-check of §3.5 reads it. `buildableSystems` is not computed from
it: what the builder can produce and what this clan is willing to build
are two decisions, and a computed value would give a wrong answer with
no error.

### What is derived rather than recorded

These values come from a value that already exists:

- the host that a deployment connects to is `knownHosts.<machine>.endPoint`,
  which `clan.core.networking.targetHost` also uses
  (`nixosModules/shared.nix`). There is one spelling, and nothing must be
  kept in agreement. A machine without an `endPoint` is an assertion of
  the master module, not a fallback;
- a machine is built when its `system` is in `buildableSystems`
  (`isBuildable`, `buildableMachines`, §3.5);
- a machine is deployed to when it is built and its zone resolves to a
  cache host: `deployableMachines`, `isDeployable`. Only such a machine
  runs the deploy agent (its `enable` defaults to
  `isDeployable hostName`), is in the sign scope of a policy, or trusts
  a policy key. `straylight`, `rpi-cdg-hass` and `straylight-darwin` are
  not deployable;
- the policies that have keys are `signedPolicies`: every policy whose
  sign scope is not empty. A policy that only machines that are never
  deployed to name gets no keypair, no row in either table and no place
  in a key set;
- the reference rule of a policy is `refRuleOf`, a structure and not a
  regular expression: `{ kind = "literal"; ref = "refs/heads/<adminBranch>"; }`
  for `admin`, and `{ kind = "ownerPrefix"; prefix = "refs/heads/<login>"; }`
  for `user-<login>`. `byPolicy` gives the rule and the machines of each
  signed policy;
- the zone of a machine comes from `zoneFromHostname` of destiny-core
  (§3.4), and `zoneByMachine` has priority over it (`zoneOf`).
  `receiverOf` and `zoneMachinesOf` follow from `zoneReceivers`;
- the name of a zone cache comes from `buildCacheOf <zone>` (§10.4):
  `build-cache-<zone of the receiver>.<tailnetDomain>`. The zones without
  a receiver of their own thus use the name of the zone that serves them.
  `tailnetDomain` is read from `inputs.destiny-config.lib`.

The table is the one input of five generated artefacts: the accepted-key
table of the deploy agent of each machine and the `trusted-public-keys`
entries (§7.8, §12.4), the role map that `RolesFromMachineOwner` reads
(§4.5.3), the authorisation rules and the force schedulers (§4.5.5), the
signing policy table (§7.3), and the zone machine table of each
receiver, which carries the accepted keys of each machine of the zone
and not those of the receiver (§12.7). The gitolite grants of §14.2 are
written by hand from the same rows. They are not generated.

The table also **reads** the public half of every policy key, with
`clanLib.getPublicValue` (§7.8). The first two artefacts need the bytes
of a key and not only the version that names it. The flake argument of
that read is `self`, which is what `clan.core.settings.directory`
resolves to in the evaluation of a machine. `ci/ownership.nix` thus
provides:

- `publicKeyOf <policy> <version>`, which removes the trailing newline,
  because a newline in `trusted-public-keys` makes every verification
  fail. It throws, with the command to run, when the var is not
  generated;
- `keyNameOf <policy> <version>`, `clan-<policy>-<version>`;
- `liveKeysOf`, the keys that bind a policy;
- `integrityKeysOf`, the live and retired keys of a policy, which only
  show that a path is intact;
- `acceptedKeysOf <machine>`, the live keys of the policies that a
  machine accepts;
- `integrityTrustedPublicKeys`, the live and retired keys of every signed
  policy in the spelling of `trusted-public-keys` (§12.4).

`nixosModules/ci/clan-signer.nix` exports only its account name. A
machine that only verifies a signature reads nothing of the signer.

The generator name of that read is
`self.lib.ci.generators.signingPolicyKey` (§15.8), because the
flake-level read and the generator declaration of the signer must spell
it identically.

An owner accepts the `admin` key by default, so that an administrator
can deploy the machine of the owner without the branch of the owner. An
owner who does not accept it lists only their own policy in
`acceptedSigningPolicies`. A reference rule selects the policy, and the
signer resolves the reference itself. An administrator who pushes the
branch of an owner thus signs with the key of the owner, which is
impersonation and not a workaround.

The signer host is an exception: `clan-signer.nix` asserts that its host
accepts the `admin` policy and no other, because the party that can
activate a closure there holds every signing key.

### What destiny-config provides

- `lib.tailnetDomain`, the DNS domain of the names of the tailnet, which
  `buildCacheOf` reads;
- `clan-destiny.typed-tags.knownHosts.<machine>` for each machine of the
  table: an `endPoint`, the `hostNames` of the host key entry, which must
  contain the `endPoint`, and `sshPubKey`. The master module asserts the
  first two for every machine and every receiver.

## 15.3 Ports

The modules read two ports from `config.lib.clan-destiny.ports`:

| Name | Read by | Purpose |
|---|---|---|
| `buildbot.master.pbTLS` | the defaults of `clan-destiny.ci.buildbot-master.pbPort`, `clan-destiny.ci.buildbot-worker.master.port` and `clan-destiny.ci.gitolite-hook.master.port` | the worker listener of the master (§5.3, §14.1) |
| `nixGrpc` | `nixosModules/nix-grpc-store.nix` (the `listen` address of the daemon, the firewall rule and `daemonEgressPorts`) and `nixosModules/ci/buildbot-master.nix` (the store URI of each receiver) | the gRPC listener of §10.3 |

The web interface has no port of its own. The master listens on a
filesystem socket (§4.1), and nginx serves it on the ports 80 and 443.
The zone cache also listens on a filesystem socket, and nginx serves it
on port 80 (§10.4).

### What destiny-config provides

`config.lib.clan-destiny.ports`, with `buildbot.master.pbTLS` and
`nixGrpc`. Each port must be outside the ephemeral port range of the
hosts, so that the kernel does not give it to an outgoing connection.

## 15.4 DNS

clan-destiny creates no DNS record. The configuration needs these names
to resolve on every device of the tailnet:

- the DNS name of the web interface,
  `clan-destiny.ci.buildbot-master.domain`. It must resolve to the
  tailnet addresses of the master host, because the virtual host listens
  on those addresses only. §4.3.1 gives the constraints on the record;
- one name for each zone cache, `buildCacheOf <zone>`:
  `build-cache-<zone>.<tailnetDomain>`, where `<zone>` is the zone of the
  receiver. It must resolve to the tailnet addresses of the receiver of
  that zone, where the cache listens (§10.4). `cfr` and `cfr2` have no
  name of their own, because their machines use the cache of `cdg`;
- the `endPoint` of each machine, which the master, the build host and
  the signer connect to with ssh, and which the store URI of a receiver
  contains.

### What destiny-config provides

`lib.tailnetDomain`. The records themselves are in the DNS zones of the
deployment, which no repository of this specification manages.

## 15.5 Tailscale

clan-destiny holds no tailnet policy. Each listener binds every address,
and the firewall of the host opens its port on the interfaces of one
typed-tags interface role only (`interfaceRole`, §15.16). The tailnet
policy is the second control.

The tailnet policy must let these connections pass, and it needs no
other rule for this specification:

| From | To | Port | Purpose |
|---|---|---|---|
| the devices of the clan users | the master host | tcp 80 and 443 | the web interface. Port 80 only answers with the redirect to 443 |
| the build host | the master host | `ports.buildbot.master.pbTLS` | the worker connects to the listener of the master. Without this, the worker never attaches and every build request waits (§12.6) |
| the build host | each receiver | `ports.nixGrpc` | the copy of a signed closure (§10.3) |
| each deployable machine, and the build host | the receiver of its zone | tcp 80 | substitution from the zone cache (§10.4) |
| the build host | the signer host | tcp 22 | the sign request (§7.6) |
| the signer host | the build host | tcp 22 | the store and the records of the build host (§7.7) |
| the master host | each deployable machine | tcp 22 | the probe and the activation (§12.3) |
| the build host | each receiver | tcp 22 | `register-root` and `add-signatures` (§12.7, §12.11) |
| the build host and the signer host | the git server host | tcp 22 | the read-only git credential (§8.5) |

The two rules for the listener of the master and for the gRPC listener
have different destinations and must stay separate. One rule that named
both destinations and both ports would also let the build host reach the
gRPC port of the master host and the worker listener of the receivers.

A tailnet rule cannot distinguish the clan users on the web interface:
a rule applies to a source device, and the web interface is one port.
§4.5 gives the policy for each user.

No ssh connection depends on the path that it takes, because both ends
check a host key and a client key.

The typed-tags host table has a `tailscale.tags` list for each host
(`nixosModules/typed-tags.nix`), and `clan-destiny tailscale apply-tags`
of the destiny-core toolbelt sends it to the tailnet. The command
replaces the whole tag list of a device, so the list of a host must
contain every tag of the host and not only the tags of this
specification. The command does not change a host whose list is empty.
`clan-destiny tailscale apply-acls` sends the policy. Each command has
`--dry-run`.

### What destiny-config provides

The tailnet policy with the rules above, and the tags of the hosts that
the rules name.

## 15.6 Certificates and nginx

`nixosModules/ci/buildbot-master.nix` defines the virtual host of §4.3.4
on `clan-destiny.ci.buildbot-master.listenAddresses`, ports 80 and 443,
with `forceSSL`. It reads the certificate from
`<clan-destiny.nginx.certsDirectory>/<domain>/chain.pem` and `key.pem`,
which the vault agent of nginx writes (§4.3.3).

The master module appends its domain to
`clan-destiny.nginx.certbotDomains` itself. Thus an enabled master
always asks for its certificate, and no host configuration sets that
option for the web interface.

The nginx package has the modules `brotli`, `dav`, `moreheaders` and
`pam` (`packages.nginxWithPamSupport` in the `flake.nix` of
clan-destiny). The identity assertion relies on the socket and not on a
signature (§4.4.4), so the web interface needs no other nginx module.

The master module asserts that nginx can authenticate against the local
account database: the `nginx` account is in the `shadow` group, and
`NoNewPrivileges` of the nginx unit is false.

`nixosModules/unbound.nix` needs no setting for the web interface
(§4.3.1).

`nixosModules/ci/harmonia.nix` enables nginx on a receiver and defines
the virtual host of the zone cache on port 80 of
`clan-destiny.ci.harmonia.listenAddresses`. The zone cache has no
certificate (§10.4).

### What destiny-config provides

- a certbot instance (`clan-destiny.certbot-vault.instances`) whose
  domain list contains the DNS name of the web interface, with the DNS
  credential of that instance (§4.3.2);
- `clan-destiny.nginx.enable` and the PAM arrangement of nginx on the
  master host;
- the firewall rules of the master host for tcp 80 and 443 on the
  interfaces of the tailnet. The master module opens only the port of
  the worker listener;
- the firewall rule of each receiver for tcp 80 on the interfaces of the
  tailnet;
- the two `listenAddresses` lists (§15.16).

## 15.7 Certificate authorities

There are two authorities, with different algorithms.

| Authority | Algorithm | Used by | Why |
|---|---|---|---|
| buildbot | ed25519 | §5.3, §14.1 | Twisted accepts it |
| nix-grpc-store | ECDSA P-256 | §10.3 | the gRPC TLS stack of nix-grpc-store is tested only with RSA and ECDSA |

The nix-grpc-store authority has no other use: the `--client-ca` of the
daemon accepts every certificate that the authority signed, and an
access rule can match any of them.

The `clan-destiny buildbot` subcommands of the destiny-core toolbelt
issue both
(`library/python/toolbelt/toolbelt/commands/buildbot.py`). They run
cfssl through `toolbelt/commands/utils/cfssl.py`:

| Command | Produces |
|---|---|
| `buildbot rotate-ca-cert` | the buildbot authority. The certificate goes to the clan var `clan-destiny-buildbot-common/pbTlsCaCert`, and the key to `pass` |
| `buildbot rotate-server-cert` | the server certificate and key of the master, as the clan vars `clan-destiny-buildbot-master/pbTlsCertChain` and `pbTlsKey`. The certificate file contains the chain to the authority, because the listener reads one file |
| `buildbot rotate-grpc-ca-cert` | the nix-grpc-store authority. The certificate goes to `clan-destiny-nix-grpc-store-common/tlsCaCert`, and the key to `pass` |
| `buildbot rotate-grpc-cert` | the certificate of one gRPC peer, as `clan-destiny-nix-grpc-store/tlsCert` and `tlsKey` of the machine. `--usage` is `server`, `client` or `both` |

Each command takes `--common-name`, `--machine` (the clan machine that
`clan vars set` runs for), `--expiry` and `--pass-dir`. The default
expiry is one hundred years: an operator rotates an authority when
necessary, and an expiry date would stop the pipeline without a warning.
The default `pass` directories are `net/clan-destiny/pki/buildbot` and
`net/clan-destiny/pki/nix-grpc-store`, and the key of an authority is
`tls_ca_key` there. No host holds the key of an authority.

The common name of the server certificate of the master must be the name
that the worker and the hook connect to (§15.16). The common name of the
client certificate of the build host must be the name of the access rule
of the receivers, `clan-destiny.nix-grpc-store.receiver.clientCommonName`,
which defaults to `buildbot-worker`. It is not the host name.

There is no `rotate-worker-cert` command, for the reason in §5.3.

`utils/cfssl.py` corrects the PEM label that cfssl writes for an ed25519
key: `normalize_private_key` replaces `Ed25519 PRIVATE KEY` with
`PRIVATE KEY` (§5.3). The body is PKCS#8, so the label is the only
change. pyOpenSSL, which reads the key of the master, selects the parser
from the label and refuses the label of cfssl. The `vault` subcommands
of the toolbelt call cfssl directly and keep the label of cfssl, which
their one consumer reads: OpenBao is written in Go, and Go matches the
PEM type by its suffix.

The same command group has `buildbot repair-signatures` (§12.11).

## 15.8 Clan vars

The modules declare twelve generators. No generator of clan-destiny
sets `validation`, and these twelve do not either: each of them either
has a script with no parameter, where a hash would replace a key, or is
written from outside, where there is no Nix-level input to hash
(§11.7).

| Generator | `share` | Files | On |
|---|---|---|---|
| `clan-destiny-buildbot-common` | yes | `pbTlsCaCert` (public) | the master host and the build host declare it. The worker and the hook read it |
| `clan-destiny-buildbot-master` | no | `pbTlsCertChain` (public), `pbTlsKey` (secret, `owner = buildbot-master`, `mode = "0400"`) | the master host |
| `clan-destiny-buildbot-worker-<worker>` | yes | `password` (secret, `mode = "0400"`, the owner is the account of the declaring module) | the master host, where `buildbot-master` owns it, and the build host, where `buildbot-worker` owns it. `<worker>` is the machine name of the worker, which is `buildHost` |
| `clan-destiny-buildbot-change-source` | yes | `password` (secret, `owner = buildbot-master`, `group = buildbot-change-source`, `mode = "0440"`) | the master host. The hook of the git server runs on the same host as the gitolite account, a member of `buildbot-change-source`, and reads this file. The hook module declares no generator (§14.1) |
| `clan-destiny-nix-grpc-store-common` | yes | `tlsCaCert` (public) | every gRPC peer, and the master host |
| `clan-destiny-nix-grpc-store` | no | `tlsCert` (public), `tlsKey` (secret, `mode = "0400"`, `owner = clan-destiny.nix-grpc-store.certificateOwner`) | each host that enables `client` or `receiver` of the module: each receiver, the build host, and the master host |
| `clan-destiny-signing-policy-<policy>-<v>` | yes | `secret-key` (secret, `owner = clan-signer`, `mode = "0400"`), `public-key` (public) | the private half is on the signer host only, and only while the version is `live`. Every deployable machine reads the public half while the version is `live` or `retired` |
| `clan-destiny-ci-git-key` | yes | `privateKey` (secret, `owner = root`, `group = clan-destiny-ci`, `mode = "0440"`), `publicKey` (public) | the private half is on the build host and the signer host. An operator copies the public half into gitolite-admin (§14.2) |
| `clan-destiny-deploy-activate-key` | yes | `privateKey` (secret, `owner = buildbot-master`, `mode = "0400"`), `publicKey` (public) | the private half is on the master host only. Every machine that runs the deploy agent reads the public half |
| `clan-destiny-deploy-register-root-key` | yes | `privateKey` (secret, `owner = buildbot-worker`, `mode = "0400"`), `publicKey` (public) | the private half is on the build host only. Each receiver reads the public half |
| `clan-destiny-signer-sign-request-key` | yes | `privateKey` (secret, `owner = buildbot-worker`, `mode = "0400"`), `publicKey` (public) | the private half is on the build host only. The signer host reads the public half for the `authorized_keys` of `clan-signer` |
| `clan-destiny-signer-build-host-key` | yes | `privateKey` (secret, `owner = clan-signer`, `mode = "0400"`), `publicKey` (public) | the private half is on the signer host only. The build host reads the public half for the `authorized_keys` of `clan-signer-store` |

Notes on these shapes follow.

**Nine of these names are identifiers in
`library/nix/ci/generators.nix`**, read as `self.lib.ci.generators`:
`ciGitKey`, `buildbotCommon`, `buildbotWorkerPassword` (a function of
the worker name), `buildbotChangeSource`, `deployActivateKey`,
`deployRegisterRootKey`, `signerSignRequestKey`, `signerBuildHostKey`
and `signingPolicyKey` (a function of the policy and the version). A
name is not a setting. It names a directory of the repository,
`vars/shared/<name>/`, and not all the readers of that directory are
NixOS modules: `ci/ownership.nix` reads a public half at the flake level
(§15.2), and the gate names generators in its report (§11.5). A name
that many readers must spell identically has one spelling, and no module
declares an option for it.

The other three names, `clan-destiny-buildbot-master` and the two
`clan-destiny-nix-grpc-store` names, are `let` bindings or literals in
the one module that declares and reads each. The toolbelt spells these
three, and `clan-destiny-buildbot-common`, as constants of
`commands/buildbot.py`. The **definition** of a generator also stays in
the module that declares it: a definition is read only during the
evaluation of a machine, and it needs `pkgs` for its `runtimeInputs`,
which the flake level does not have. Three definitions that more than
one module uses are distributed through `config.lib`:
`config.lib.clan-destiny.ci-deploy-keys.mkKeyGenerator`
(`nixosModules/ci/deploy-keys.nix`), and `mkPasswordGenerator` and
`caGenerator` of `config.lib.clan-destiny.ci-buildbot-worker`.

**A module declares a generator under its `enable`.** Each module that
declares generators does so under `cfg.enable`, together with the
accounts and the groups that own the files: the secrets are installed
for them at activation, and an owner that does not exist on the host
makes that activation fail. `clan vars generate` creates a generator
only for a machine whose evaluation declares it. Every reader of a
public half throws, with the command to run, when the var is missing
(`publicKeyOf` in `ci/ownership.nix` and in `ci/deploy-keys.nix`,
§16.23). The modules that declare generators are
`ci/buildbot-master.nix`, `ci/buildbot-worker.nix`, `ci/clan-signer.nix`,
`ci/git-credential.nix` and `nix-grpc-store.nix`. The last one declares
its two generators when `client.enable` or `receiver.enable` is true.
The evaluator module and the signer module both enable
`ci/git-credential.nix`, because two modules cannot declare the same
generator without a duplicate definition.

The signer and its store account each read the public half of the other.
A public half is in the repository in clear text, so a machine can read
it when it does not declare the generator. Thus the vars must exist in
the repository before a host that reads them evaluates, and the hosts of
the two generators must be enabled together.

**There are two passwords.** The worker password authenticates a worker
to the worker listener of the master. The change-source password
authenticates the gitolite hook to the same listener (§14.1). They are
separate because their holders have different trust, and because a
rotation of one must not interrupt the other.

**The worker password is a shared generator named after the worker**,
not a per-machine generator, because the master and the worker need the
same value. `library/nix/clanServices/remote-builder/default.nix` uses
the same shape for its keypairs.

**The signing keys and the four ssh keys are shared generators with a
public file and a private file.** With `share = true`, one keypair
serves the whole clan and not one for each machine. A public file is not
secret, so it is in clear text at
`vars/shared/<generator>/<file>/value`, where the evaluation of every
machine can read it. §7.8 gives the consequence of a private half in the
repository.

**The two deploy keys are two generators.** `deploy` is an attribute of
a *file* (clan-core, `nixosModules/clanCore/vars/interface.nix:81`), and
the sops mapping takes only `owner`, `group`, `mode`, `neededForUsers`
and `restartUnits` from it
(`nixosModules/clanCore/vars/secret/sops/generators-to-sops.nix:55-71`).
Thus nothing in the definition of a generator can say *which machine* a
file goes to. A machine gets a secret because its own evaluation
declares the generator, and a shared generator gives the same file set
to every machine that declares it. One generator for both keys would
thus put the private key of the master on the build host, which is the
separation that §12.3 makes. Each key is its own generator, and only the
module that owns the private half declares it. Both public halves stay
readable everywhere, so the module that writes an `authorized_keys` line
reads both.

The two signer ssh keys follow the same rule, one for each direction
(§7.7): `ci/buildbot-worker.nix` declares the caller key on the build
host, and `ci/clan-signer.nix` declares the store key on the signer
host. Each `authorized_keys` line on the other end is built from the
public half of the other module. One generator for both directions would
put the key that reaches the build host from the signer on the build
host, where the account that a compromised master runs commands as could
read it.

**A signing key generator is for one signing policy and one version.**
Its script removes the surrounding whitespace of both files, and writes
no trailing newline that `nix-store --generate-binary-cache-key` did not
write (§7.8). It is for one version, because the rotation of §7.9 has
the signer hold two private halves of one policy at the same time, and
one generator holds one keypair. It is for one policy, although one
signer account holds every policy: a generator is a keypair, and §7.1
gives each policy its own keypair. The version in the generator name is
the version in the key name of §7.3, `clan-<policy>-<v>`. A new version
is a new generator, so the key that is in use is not replaced. A version
is never generated again in place (§7.8). The signer declares the
generator of a `live` version only. Thus a version that is `retired` or
`revoked` is removed from the signer host at the next deployment, and
its public half stays in the repository.

**root owns the continuous integration git key, and a group reads it.**
It is the one secret here with many readers: the evaluator and the store
account on the build host, and the signer on its own host. A group gives
a file to many uids, and a shared generator gives it to two hosts. No
reader can write it, so the owner is root and not one of the readers.
The key can only read repositories that every machine of the clan can
already read (§8.5), so one key for all the readers separates nothing
that was separate. The signing key stays with one uid.

**The TLS pairs follow the OpenBao arrangement**: the certificate of the
authority is in a shared public var, the leaf certificate and its key
are per machine, and the toolbelt writes all four, not a generator
script. These generators have persisted `multiline` prompts and no
script, and the toolbelt fills them with `clan vars set`
(`toolbelt/commands/utils/clan.py`, `vars_set`).

### Existing generators that the master host instantiates

- `clan-destiny-nginx` (`nixosModules/nginx.nix`), because the master
  module appends its domain to `certbotDomains` (§4.3.3, §15.6). It
  holds the AppRole credentials of the vault agent of nginx (§15.9).
- `clan-destiny-certbot-vault` (`nixosModules/certbot-vault.nix`) holds
  the DNS credential of each certbot instance (§4.3.2). The web
  interface adds no prompt to it when its domain is in an instance that
  already exists.

### Operational consequences

`clan vars generate` runs on the branch that holds the vars,
`adminBranch`, and its output is committed before the gate of §11 can
give a result, because the gate reads the source tree of a commit
(§11.3). An untracked file is not in the flake, and a reader sees it as
a missing file. Vars exist only on that branch (§14.2).

Each secret file is encrypted to the machines that deploy it and to the
operator, through `clan.core.sops.defaultGroups` and the per-machine
symlink that `deploy = true` creates. When a machine is added to the
deployment set of a shared secret, `clan vars` thus writes that secret
again, and rule 3 of the gate of §11.5 verifies it.

### What destiny-config provides

The `enable` of each module on its host (§15.15), which is what declares
the generators, and `clan-destiny.nix-grpc-store.certificateOwner`
(§15.16).

## 15.9 OpenBao

The pipeline adds nothing to OpenBao: no policy, no AppRole and no
generator. Every credential of this specification is a clan var (§15.8),
with the exceptions of §19.3.

The `buildbot-workers` policy of the toolbelt
(`library/python/toolbelt/toolbelt/vault_policies/buildbot-workers.hcl`),
which grants read on `kv/data/buildbot/workers/*`, is **not** used. It
is for the `HashiCorpVaultKvSecretProvider` of buildbot, which this
configuration does not use.

The web certificate uses the existing arrangement: certbot writes it to
OpenBao, and the vault agent of nginx on the master host reads it with
the `nginx` AppRole (§4.3.3). That AppRole must be provisioned for the
master host (§15.10).

## 15.10 The one-time operator commands

An operator runs these commands when a new deployment or a new machine
is set up. `<master host>`, `<signer host>` and the other placeholders
are machine names of the clan.

1. The certificates, after the modules are enabled, because each command
   fills a prompt of a generator that an `enable` declares (§15.7,
   §15.8):

       clan-destiny buildbot rotate-ca-cert --common-name <name> --machine <master host>
       clan-destiny buildbot rotate-server-cert --common-name <name the worker connects to> --machine <master host>
       clan-destiny buildbot rotate-grpc-ca-cert --common-name <name> --machine <a gRPC peer>
       clan-destiny buildbot rotate-grpc-cert --common-name <name the build host connects to> --usage server --machine <receiver>
       clan-destiny buildbot rotate-grpc-cert --common-name buildbot-worker --usage client --machine <build host>

   `rotate-grpc-cert` runs one time for each peer.

2. `clan vars generate`, on the branch that holds the vars. It creates
   the signing keypairs, the continuous integration git keypair, the two
   deploy keypairs, the two signer ssh keypairs and the two passwords
   (§15.8). Then commit the result.

3. The grants of §14.2, written by hand and pushed to `gitolite-admin`:
   the read grant for the continuous integration key, with its public
   half copied from
   `vars/shared/clan-destiny-ci-git-key/publicKey/value`;
   `option ENV.BUILDBOT_NOTIFY = 1` on the repository; and one stanza
   for each machine owner.

4. After the signer host is deployed, on that host:

       sudo -u clan-signer clan-destiny-signer check

   It lists every policy and tells which policies, if any, cannot sign
   there (§7.6). The command on the PATH of that host is a wrapper that
   sets the git environment of the forced command and gives `--config`
   with the rendered table.

5. The tailnet policy and the tags of §15.5, each with `--dry-run`
   first:

       clan-destiny tailscale apply-acls
       clan-destiny tailscale apply-tags

6. The AppRole of the vault agent of nginx on the master host (§15.9):

       clan-destiny vault rotate-approle --role nginx --vault-policy nginx \
         --machine <master host> --vars-generator clan-destiny-nginx

7. The first issue of the web certificate, on the host that runs certbot:

       sudo -u certbot -- certbot-<instance> -d <domain of the web interface>

8. The DNS records of §15.4.

No command of this list generates a key by hand: every keypair is behind
a generator (§15.8), so step 2 is the only step that makes keys, and it
is repeatable. The host key of the git server is not in this list,
because every machine already trusts it (§15.12).

## 15.11 Hardware addresses

The typed-tags host table has a `macAddresses` list for each host
(`clan-destiny.typed-tags.knownHosts.<host>.macAddresses` in
`library/nix/nixosModules/typed-tags.nix`): the hardware addresses of
the wired interfaces of the host, for wake-on-LAN. The default is the
empty list.

`clan-destiny.ci.buildbot-master.worker.wakeOnLan.macAddress` defaults
to the first element of the list of the build host. The master module
warns when the list has more than one element, so that the choice of an
interface is recorded and not left to the order of the list. An empty
list is an assertion, with a message that tells to add the address to
the host table or to set the option: `lib.head` on an empty list would
throw an error that the reader could not act on.

`worker.wakeOnLan.interface` defaults to the first interface of the
`lan` role of the master host
(`clan-destiny.typed-tags.interfacesByRole.lan`). A master host with no
such interface is an assertion: the magic packet is a link-layer
broadcast and cannot be routed (§6).

### What destiny-config provides

The `macAddresses` of the build host in the host table, and a `lan`
interface role on the master host. The values are in destiny-config
because a hardware address identifies a machine.

## 15.12 The git server's host key

The evaluator and the signer connect to gitolite with ssh. The command
is `sshCommand` of `nixosModules/ci/git-credential.nix`: `-F /dev/null`,
`IdentitiesOnly=yes`, `BatchMode=yes`, `StrictHostKeyChecking=yes`, an
explicit `UserKnownHostsFile`, `GlobalKnownHostsFile=/dev/null` and a
`ConnectTimeout`. Thus the host key of the server must be in that file
before the first request, and no other file can supply it. The file is
`clan-destiny.ci.git-credential.knownHostsFile`, which defaults to
`/etc/ssh/ssh_known_hosts`, on the build host for the evaluator and on
the signer host for the signer.

`nixosModules/ssh.nix` writes that file on every machine, from the
typed-tags host table: each entry with an `sshPubKey` becomes a
`services.openssh.knownHosts` entry with its `hostNames`. The host name
of `repository` (§15.2) is thus a host name of the entry of the git
server host. The two signer connections of §7.7 check the host key of
the other end against the same file, from entries of the same table.

This clan does not manage the **configuration** of the git server with
Nix: users, keys and grants are in the separate `gitolite-admin`
repository, and an operator edits them by hand (§14.2). The server
process, its account and its host key are those of a machine that this
clan deploys.

The explicit file is necessary for the strict setting. A service with no
home, or a forced command that gives its own options, has no
`known_hosts` file of a user. Without the option, ssh would check the
host key against a file that nobody wrote, and every connection would
fail.

### What destiny-config provides

The entry of the git server host in the host table, with its `sshPubKey`
and with the host name of `repository` in its `hostNames`.

## 15.13 The buildbot overlay in destiny-core

The pipeline uses buildbot 4.4.0a1, a prerelease, because §2.1 names
three things that it relies on and that exist only in 4.4.
`third_party/buildbot.nix` of destiny-core is the overlay that replaces
the buildbot 4.3.0 of the nixpkgs pin with that version.
`third_party/overlays.nix` imports it and puts it first in the overlay
list, which is in alphabetical order.

The master and the worker build from the repository tarball of the tag
`v4.4.0a1`. The plugins build from the sdists of the GitHub release,
which contain the built web assets, so the overlay builds no JavaScript.
4.4 uses setuptools-scm, and the tarball has no git history, so the
overlay sets `SETUPTOOLS_SCM_PRETEND_VERSION`.

A move to another revision changes `version` and `srcHashes` in
`third_party/buildbot.nix`, removes the `fetchpatch` when the revision
contains buildbot/buildbot#9266, and runs again the mypy run of §13, the
`MasterConfig.loadFromDict(initialize())` check, and the buildbot
citations of §4 and §9 against the new revision (§20.14). When the
nixpkgs pin packages 4.4 or later, the overlay and its two lines in
`overlays.nix` are removed.

The overlay is in destiny-core and not in clan-destiny, because
destiny-core needs it first. `library/python/buildbot/master` is built
and type checked against `pkgs.buildbot` in the package set of
destiny-core: `flake.nix` builds `_module.args.pkgs` with this overlay
list, and `library/python/buildbot/master/flake-module.nix` converts
`pkgs.buildbot` with `python3Packages.toPythonModule`. It is the only
package of destiny-core that names buildbot, which is the point of
§13.1: the other packages are built and checked in environments that do
not need this overlay.

`buildbot-worker` comes from the top level and not from
`python3Packages`, which has no attribute of that name. The overlay
exports it from `buildbotPackages`, beside `buildbot`. It is already a
Python module, so it needs no conversion. It is a dependency of the
master package (`library/python/buildbot/master/package.nix`), because
`LocalWorker` refuses to start without it, and it reaches the devShell
of the master through the `propagatedBuildInputs` of the package.

A `nixpkgs.overlays` setting in a clan-destiny NixOS module applies to
machines and never to the package set of destiny-core, and destiny-core
cannot import from clan-destiny, because the dependency goes the other
way. The overlay in destiny-core serves both: every clan-destiny machine
imports the whole list, in `library/nix/nixosModules/shared.nix`,
`library/nix/nixosModules/home-kal.nix` and
`machines/straylight-darwin/configuration.nix`.

The overlay replaces the scope that nixpkgs builds at
`pkgs/top-level/all-packages.nix:1294`, with `overrideScope`, and exports
the five names that file inherits from it at `:1297-1302`: `buildbot`,
`buildbot-ui`, `buildbot-full`, `buildbot-plugins` and
`buildbot-worker`. All of them must move together: buildbot finds a
plugin through the `buildbot.www` setuptools entry point group, so a
plugin that stays at 4.3.0 is a web interface that fails at run time and
not a build that fails. `buildbot-pkg` is a `throw` with a reason,
because 4.4 has no `pkg/` directory to build it from and its plugins do
not depend on it.

The overlay changes these attributes of the two packages:

- `buildbot`: the source and the version, two patches (below),
  `doCheck = false`, an empty `nativeCheckInputs`, and
  `pythonImportsCheck` for `buildbot`, `buildbot.interfaces` and
  `buildbot.test.steps`. `postPatch` creates `buildbot/py.typed`, so
  that mypy reads the annotations of buildbot. The upstream test suite
  does not run: it takes about one hour and tests an alpha release, and
  the type check of `library/python/buildbot` tests the interfaces that
  the code uses;
- `buildbot-worker`: no patch, `buildbot_worker/py.typed`, and two more
  dependencies: `importlib-metadata`, which 4.4 always requires to read
  the version of the worker, and the optional TLS dependencies of
  Twisted, which the `tls:` endpoint of §5.3 needs.

The overlay applies two patches to `buildbot`:

- the `fetchpatch` of buildbot/buildbot#9266. Without it,
  `buildbot.test` imports setuptools, and the step tests of §13 need
  `buildbot.test.steps`;
- `third_party/buildbot_pb_detach_lost_broker.patch`. When a worker
  disconnects while the master attaches it, PB never calls the logout,
  so the master keeps the dead connection. Each later login of the
  worker then fails in the arbitration of the duplicate connection,
  until the master restarts. The patch detaches the worker in
  `master/buildbot/worker/protocols/manager/pb.py` when the broker is
  already lost. A latent worker that suspends makes this case frequent
  (§6).

The overlay applies none of the three patches that the nixpkgs pin
carries for buildbot. `buildbot_worker_no_pythonpath_merging.patch` has
nothing to remove in 4.4, which does no such merge. The other two do not
apply to 4.4: `skip_test_linux_distro.patch` is for the test suite,
which the overlay does not run, and
`buildbot_master_private_docker_registry.patch` adds `registry_username`
and `registry_password` to `DockerLatentWorker`. This configuration has
no Docker latent worker, so those two options are not necessary.

### 15.13.1 The Python environment of the master

The Python environment of the master contains buildbot from one store
path. `clan-destiny.ci.buildbot-master.package` is `pkgs.buildbot`, and
the plugins are a second option,
`clan-destiny.ci.buildbot-master.plugins`. The module gives
`[ cfg.configPackage ] ++ cfg.plugins` to
`services.buildbot-master.pythonPackages`. The default plugins are
`www`, `waterfall-view`, `console-view` and `grid-view`: `initialize()`
enables the three views
(`library/python/buildbot/master/clan_destiny/buildbot/master/www.py`),
and buildbot finds each one through the `buildbot.www` entry point group
in that environment. The configuration package registers no plugin.

`buildbot-full` is not the package, because the environment would then
hold two builds of the same files, and `buildEnv` refuses the conflict:

1. The upstream module makes the environment from
   `cfg.pythonPackages self ++ [ package ]`, where `package` is
   `toPythonModule cfg.package` (nixpkgs,
   `nixos/modules/services/continuous-integration/buildbot/master.nix:13`,
   `:277`).
2. `buildbot-full` is `withPlugins`, whose `lib` is a symlink to the
   `lib` of `buildbot` as nixpkgs builds it, an application
   (`pkgs/development/tools/continuous-integration/buildbot/master.nix:47-73`,
   `:67`).
3. The configuration package depends on `toPythonModule pkgs.buildbot`
   (§13.1). `toPythonModule` changes `passthru.pythonModule`
   (`pkgs/development/interpreters/python/python-packages-base.nix:155-166`),
   and `mk-python-derivation` reads it through `finalAttrs`: a Python
   module gets `pythonMetadataCheckHook`, and an application does not
   (`pkgs/development/interpreters/python/mk-python-derivation.nix:359`).
   The comment "Use passthru in order to prevent rebuilds" at `:158` is
   thus not true for this derivation: the module and the application are
   two store paths.

With `package = pkgs.buildbot`, item 1 and item 3 give the same store
path, so the environment contains it one time. The plugins of the
overlay remove their dependency on buildbot (`pythonRemoveDeps`), so
they add no second copy.

The module also gives `pkgs.openssh` to
`services.buildbot-master.packages`, because the deploy steps that run
on the master use ssh (§12.3).

## 15.14 The string-coercible guard in `attrsToEnvironmentString`

`library/nix/attrsToEnvironmentString.nix` of destiny-core turns an
attribute set into `NAME=value` lines, with one condition that stops the
recursion:

    if builtins.isAttrs value && !(lib.isStringLike value) then

A value that coerces to a string is an attribute set with `outPath` or
`__toString`: a derivation, and also a flake input or a source tree,
which have `outPath` and are not derivations. Each of them refers to
itself (`all`, `outputs`, `inputs.self`). A recursion without the guard
goes into them and ends in
`error: stack overflow; max-call-depth exceeded`, not in a wrong value.
With the guard, such a value is a leaf, and `toString` gives its path.
`lib.isDerivation` alone would not cover a flake input, because it tests
`type == "derivation"` only.

The function has two callers in clan-destiny.
`nixosModules/ci/clan-signer.nix` calls it with `export = true` on the
environment of the git credential, to write the `export` lines of the
forced command and of the operator command of the signer: sshd gives no
environment to a forced command, so a shell script sets it.
`nixosModules/home-kal.nix` calls it for a zsh environment. Both callers
give strings.

The settings of §4.6 do not use it. They are a JSON file, and
`builtins.toJSON` coerces an attribute set with `outPath` to a string,
so such a value is already a leaf there.

The function quotes each value with `lib.escapeShellArg`, which is the
correct form for a shell script. It is the wrong form for a systemd
`EnvironmentFile`, and that is one of the reasons why §4.6 does not use
one: the parser of systemd knows no escape in single quotes and keeps
the quotes that it got in the value, so a value that contains a single
quote does not survive.

## 15.15 The module registrations in `shared.nix`

`flake.nixosModules` (`library/nix/nixosModules/flake-module.nix`) is a
flat attribute set of paths, and a name in it reaches no machine.
`library/nix/nixosModules/shared.nix` has an explicit `imports` list,
which every machine evaluates. It names every module of the pipeline, in
the alphabetical order of the list:

    self.nixosModules.ci-buildbot-master
    self.nixosModules.ci-buildbot-worker
    self.nixosModules.ci-clan-evaluator
    self.nixosModules.ci-clan-signer
    self.nixosModules.ci-clan-signer-store
    self.nixosModules.ci-deploy-agent
    self.nixosModules.ci-deploy-keys
    self.nixosModules.ci-git-credential
    self.nixosModules.ci-gitolite-hook
    self.nixosModules.ci-harmonia
    self.nixosModules.ci-ownership-assertions
    self.nixosModules.nix-grpc-store
    self.nixosModules.sleep-inhibitors

The files of the `ci-` modules are in `library/nix/nixosModules/ci/`,
and the flat attribute set keeps the prefix in the names.

The list also has the modules of two flake inputs, which
`nix-grpc-store.nix` and `ci/harmonia.nix` configure:

    harmonia.nixosModules.harmonia
    nix-grpc-store.nixosModules.client
    nix-grpc-store.nixosModules.server

The inputs are `harmonia` (`github:nix-community/harmonia`) and
`nix-grpc-store` (`github:Mic92/nix-grpc-store`) in the `flake.nix` of
clan-destiny, each with `inputs.nixpkgs.follows = "nixpkgs"`.

Every module is imported fleet-wide and enabled for each host. The
import makes the options exist, and the `enable` option decides where
something runs. The other single-host modules of that list work the same
way. Three modules have no `enable` that a host sets:

- `ci-deploy-agent`: its `enable` defaults to `isDeployable hostName`
  (§15.2), because §3.1 installs the agent on every machine that is
  deployed to. A receiver asserts that it is on, and so does the worker
  module on the build host;
- `ci-ownership-assertions` has no `enable`, because the assertions and
  the warnings of §15.2 report a machine that the pipeline does not know.
  A module that only the correctly configured hosts imported would
  report nothing;
- `ci-deploy-keys` defines only `config.lib` helpers.

`ci-git-credential` and `sleep-inhibitors` are enabled by the modules
that need them: the evaluator and the signer enable the first, and the
worker and the evaluator enable the second.

The other modules are enabled in the configuration of each host, in
destiny-config. Each module asserts what its position requires:

| Module | Host | Assertions on its position |
|---|---|---|
| `clan-destiny.ci.buildbot-master` | the master host | the signer host is not the build host; a nix-grpc-store generator is declared on this host; nginx can authenticate with PAM |
| `clan-destiny.ci.gitolite-hook` | the git server host, which is the master host | gitolite runs there; the master runs there; `repositoryBase` is a prefix of `self.lib.ci.ownership.repository` (§14.1) |
| `clan-destiny.ci.buildbot-worker`, `clan-destiny.ci.clan-evaluator`, `clan-destiny.ci.clan-signer-store`, `clan-destiny.nix-grpc-store.client` | the build host, `wks-sfo-wintermute` | the deploy agent is enabled (worker); the evaluator runs on the same host, and the trusted users of the nix daemon are root and, conditionally, the remote-builder account (store account, §7.7) |
| `clan-destiny.ci.clan-signer` | the signer host | its host is not the build host, and runs no worker, no master and no evaluator; its host accepts only the `admin` policy; the time budget of a sign request is shorter than the deadline of the sign step |
| `clan-destiny.ci.harmonia`, `clan-destiny.nix-grpc-store.receiver` | each receiver, `nsrv-sfo-ashpool` and `nsrv-cdg-jellicent` | the host is a receiver in `zoneReceivers`; the zone cache has no signing key |

The hook module has these defaults besides `master.host` (§15.16): the
port, `ports.buildbot.master.pbTLS`; the login of the change source,
`gitolite`; `repositoryBase`,
`git+ssh://gitolite@gitolite.kalessin.fr`; a timeout of 10 seconds for
one attempt; 3 attempts; and a first wait of 5 seconds, which doubles
for each later attempt. It reads the change-source password through the
group `buildbot-change-source` and the certificate of the buildbot
authority from `buildbotCommon`, and it declares no generator.

A registration without an import is a failure that has no symptom: the
option exists in the evaluation of no machine, so nothing refers to it,
nothing asserts, and `nix flake check` passes. Thus each new module is
added in two places: `flake-module.nix` and the `imports` of
`shared.nix`.

### What destiny-config provides

The `enable` of the modules of the table above on each host, and the
settings of §15.16.

## 15.16 The settings that have no default

Nine options of the pipeline declare no default, so a host that enables
their module does not evaluate until each is set. No module can derive
them: each is a fact about the network or the names of the deployment
that a module cannot read from the machine that it evaluates.
destiny-config sets all nine.

| Option | Where | Value |
|---|---|---|
| `clan-destiny.ci.buildbot-master.domain` | the master host | the DNS name of the web interface, which is the name of the certificate of §15.6 |
| `clan-destiny.ci.buildbot-master.listenAddresses` | the master host | the tailnet addresses of that host |
| `clan-destiny.ci.buildbot-master.interfaceRole` | the master host | the typed-tags interface role of the tailnet |
| `clan-destiny.ci.buildbot-master.signer.host` | the master host | the machine name of the signer host |
| `clan-destiny.ci.buildbot-worker.master.host` | the build host | the name of the master, as its certificate carries it |
| `clan-destiny.ci.gitolite-hook.master.host` | the git server host | the same name, which the hook connects to with TLS |
| `clan-destiny.ci.harmonia.listenAddresses` | each receiver | the tailnet addresses of that receiver |
| `clan-destiny.nix-grpc-store.certificateOwner` | the sender and the receivers | the account of the worker on the sender, `nix-grpc-daemon` on a receiver. It is necessary as soon as `client.enable` or `receiver.enable` is true, because the generator installs the key for that account |
| `clan-destiny.nix-grpc-store.interfaceRole` | the sender and the receivers | the typed-tags interface role of the tailnet |

The build host is the one host fact that has a flake-level value:
`clan-destiny.ci.buildbot-master.worker.host` and
`clan-destiny.ci.clan-signer.buildHost` both default to
`self.lib.ci.ownership.buildHost` (§15.2), which the cross-check of §3.5
also reads. The three thus name the same host unless one is set by
hand.

`interfaceRole` has the same value in both modules, for the same
reason: each listener binds every address, because a tailnet address
exists only after `tailscaled` has authenticated, and a listener bound
to it fails at boot and does not wait. The firewall opens the port on
the interfaces of the role only, with
`config.lib.clan-destiny.typed-tags.repeatForInterfaces` and
`clan-destiny.typed-tags.interfacesByRole.<role>`. The listener of the
master has a second reason, which §4.6 gives: the change source connects
to it on loopback, because the git server runs on the master host, and a
listener bound to the tailnet address alone would refuse that
connection.

The master host needs the path of the certificate of the nix-grpc-store
authority, because the master gives each receiver to the copy step as a
full store URI with `ca-cert=`. The master module thus asserts that its
host enables `clan-destiny.nix-grpc-store.client` or
`clan-destiny.nix-grpc-store.receiver`, and that host then also needs
the two nix-grpc-store options above.

The name of a zone cache is not in this table. A target, the sender and
the receiver must use the same name, so `ownership.buildCacheOf` derives
it from the zone maps and `tailnetDomain`, and no module declares an
option for it (§10.4).

The two `listenAddresses` lists are addresses and not an interface role,
because nginx binds and does not filter: the `listen` directives are
rendered from them. An address of the tailnet changes only when a node
is enrolled again. The master module asserts that its list is not empty.
