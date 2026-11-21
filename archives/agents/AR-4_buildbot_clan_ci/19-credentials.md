<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 19. Credentials

This section lists every key, certificate and password that the pipeline
adds or depends on: where each one is, what it authorises and how it is
replaced. It refers to the section that specifies each one and does not
repeat it.

Hosts are named by role: the build host is `wks-sfo-wintermute`
(`buildHost`, §15.2), the receivers are the hosts of `zoneReceivers`,
and the master host and the signer host are the hosts whose
configuration enables those modules (§15.15).

Invariants: I-5, I-6, I-9, I-11, I-13, K-3 (§18).

## 19.1 The inventory

| Name | Kind | Generator | Private holder | Public consumers | What it authorises | Rotation | Revocation | Invariants |
|---|---|---|---|---|---|---|---|---|
| signing policy key `clan-<policy>-<v>` | nix signing key, ed25519 | `clan-destiny-signing-policy-<policy>-<v>`, one for each policy and version, declared by `ci/clan-signer.nix` (§7.8, §15.8) | the signer host, `clan-signer`, 0400, while the version is `live` (§7.8) | every deployable machine: the accepted-key table of the agent holds the `live` versions of the policies that the machine accepts; `trusted-public-keys` and the integrity set of the agent hold the `live` and `retired` versions of every signed policy (§7.8, §12.10) | the activation of a closure on a machine that accepts the policy (§12.4 step 4); the integrity of a closure on every deployable machine, and the acceptance of a copy on a receiver (§12.4 step 5, §10.1) | a new version, then `retired` for the old version, gated on `check-agents` (§7.9, §12.10, §20.7) | `revoked`, then the purge (§7.10, §12.10, §20.8). A compromised `admin` key is replaced with `clan machines update` (§7.10, §20.1) | I-6, I-9, K-3 |
| master deploy key | ssh keypair, ed25519 | `clan-destiny-deploy-activate-key`, declared by `ci/buildbot-master.nix` (§12.8, §15.8) | the master host, `buildbot-master`, 0400 | the `authorized_keys` of root on every machine that runs the deploy agent, with the forced command `serve --allow ping --allow deploy` (§12.3) | `ping` and `deploy`: the activation of a closure that the agent of the target accepts (§12.4). It never authorises `register-root` | generate again, then `clan machines update` every target, the holder last. The pipeline cannot do it (§12.8, §20.6) | as rotation. A target that the rotation missed fails the probe as a target that refuses the key, not as an absent target (§12.6) | I-11 |
| builder deploy key | ssh keypair, ed25519 | `clan-destiny-deploy-register-root-key`, declared by `ci/buildbot-worker.nix` (§12.8, §15.8) | the build host, `buildbot-worker`, 0400 | the `authorized_keys` of root on each receiver, with the forced command `serve --allow ping --allow register-root --allow add-signatures` (§12.3) | `ping`, `register-root` and `add-signatures`: a root for a closure that verifies for a machine of the zone of that receiver (§12.7), and the addition, to the copies of that closure on the receiver, of a signature that verifies with an integrity key (§12.11). It cannot activate | generate again, then `clan machines update` each receiver, the holder last (§12.8, §20.6) | as rotation | I-11 |
| signer caller key | ssh keypair, ed25519 | `clan-destiny-signer-sign-request-key`, declared by `ci/buildbot-worker.nix` (§12.8, §15.8) | the build host, `buildbot-worker`, 0400 | the `authorized_keys` of `clan-signer` on the signer host, with `restrict` and the signer as its forced command (§7.6) | a request for a signature, which the checks of §7.4 decide | generate again, then `clan machines update` both hosts (§12.8, §20.6) | as rotation | I-11 |
| signer store key | ssh keypair, ed25519 | `clan-destiny-signer-build-host-key`, declared by `ci/clan-signer.nix` (§12.8, §15.8) | the signer host, `clan-signer`, 0400 | the `authorized_keys` of `clan-signer-store` on the build host, with `restrict` and `clan-destiny-signer-store` as its forced command (§7.7) | the read of a record, and the use of the store of the build host as an allowed, untrusted user of the daemon (§7.7) | generate again, then `clan machines update` both hosts (§12.8, §20.6) | as rotation | I-5, I-11 |
| CI git key | ssh keypair, ed25519 | `clan-destiny-ci-git-key`, declared by `ci/git-credential.nix` (§8.5, §15.8) | the build host and the signer host, `root:clan-destiny-ci`, 0440; `clan-evaluator`, `clan-signer-store` and `clan-signer` read it | the key directory of gitolite-admin, where an operator copies the public half by hand (§14.2) | the read of clan-destiny, destiny-core and destiny-config, and nothing else (§8.5, §16.7) | generate again, add the new public half beside the old one in gitolite-admin, `clan machines update` both holders, then remove the old half (§20.6) | remove the key from gitolite-admin (§14.2) | — |
| buildbot authority | TLS authority, ed25519 | `clan-destiny-buildbot-common` holds the certificate, which `clan-destiny buildbot rotate-ca-cert` fills (§15.7) | the `pass` store of the operator, on no host | the `trustRoots` of the worker (§5.3) and the `--trust-roots` of the gitolite hook (§14.1) | the issue of the certificate of the worker listener of the master. It thus decides which master a worker or the hook gives its password to | `rotate-ca-cert`, then `rotate-server-cert`; commit; `clan machines update` the master host and the build host (§15.7) | as rotation. Nothing checks a revocation list | — |
| master PB certificate | TLS leaf, ed25519 | `clan-destiny-buildbot-master`, which `rotate-server-cert` fills (§15.7, §15.8) | the master host, `buildbot-master`, 0400 | the worker and the hook, against the buildbot authority (§5.3, §14.1) | the identity of the master on the worker listener, for worker logins and changes (§5.3) | `rotate-server-cert`; commit; `clan machines update` the master host (§15.7) | rotate the authority | — |
| nix-grpc-store authority | TLS authority, ECDSA P-256 | `clan-destiny-nix-grpc-store-common` holds the certificate, which `rotate-grpc-ca-cert` fills (§15.7) | the `pass` store of the operator, on no host | every gRPC peer: each receiver and the build host (§10.3). The master host holds the certificate too, for the store URI that it gives to the copy step (§15.16) | the issue of the gRPC server and client certificates | `rotate-grpc-ca-cert`, then `rotate-grpc-cert` for each peer; commit; `clan machines update` those hosts (§15.7) | as rotation | — |
| nix-grpc-store certificates | TLS leaves: a server certificate on each receiver, a client certificate on the build host | `clan-destiny-nix-grpc-store`, per machine, which `rotate-grpc-cert` fills (§10.3, §15.8) | the account of `clan-destiny.nix-grpc-store.certificateOwner`, 0400: `nix-grpc-daemon` on a receiver, `buildbot-worker` on the build host (§15.16) | the other end, against the nix-grpc-store authority (§10.3) | the common name of the certificate of the build host is the identity that the access rule of a receiver matches (`cn = "buildbot-worker"`, `role = "write"`): the copy of paths with a check of their signatures, and substitution by the receiver. It runs no build there (§10.3), and §16.4 and §16.33 give the limits of what else it reaches. The certificate of a receiver authenticates the receiver to the build host | `rotate-grpc-cert` for that peer; `clan machines update` it | rotate the authority: the client authority of a receiver trusts every leaf that the authority signed (§10.3) | I-13 |
| worker password | password, 32 random bytes in hexadecimal | `clan-destiny-buildbot-worker-<worker>`, with a script, declared by the master module and the worker module (§15.8) | the master host, `buildbot-master`, 0400; the build host, `buildbot-worker`, 0400 | — | the attachment to the master as that worker, and so the reception of its build commands and the report of their results (§5.3) | generate again; commit; `clan machines update` both hosts; restart the master (§20.6) | as rotation | — |
| change-source password | password, 32 random bytes in hexadecimal | `clan-destiny-buildbot-change-source`, with a script, declared by the master module (§15.8) | the master host, `buildbot-master:buildbot-change-source`, 0440; the master and the gitolite hook read it (§14.1, §15.1) | — | the addition of any change through `PBChangeSource`. A change cannot select a signing key, because the signer resolves the reference itself (§14.1, §7.4) | generate again; commit; `clan machines update` the master host; restart the master (§20.6) | as rotation | — |
| web session secret | HMAC key, HS256 | none: buildbot creates it on its first start, in `WWWService.makeSessionSecret` (`buildbot/www/service.py:391-407`) | the PostgreSQL database of the master, in the object state of buildbot; the `buildbot-master` role, `postgres`, and any database backup can read it | — | the creation of a session cookie for any user and any group, an administrator included (§4.4.6). The signer and the targets still limit what that reaches (§3.6) | delete the state row and restart the master; every session ends (§20.13) | as rotation | — |
| web certificate | TLS leaf from a public certificate authority | none: certbot with a DNS challenge (§4.3.2) | OpenBao, under `kv/certbot/domains/`; the vault agent of nginx writes it for nginx on the master host with mode 0400 (§4.3.3) | browsers | the DNS name of the web interface | the renewal timer of certbot (§4.3.2) | not necessary: it authorises nothing in the fleet | — |
| nginx AppRole | OpenBao AppRole | the role is in OpenBao; its credentials are the `clan-destiny-nginx` var, which `clan-destiny vault rotate-approle` writes (§15.9) | the master host, the vault agent of nginx (§4.3.3) | OpenBao | the read of what the `nginx` policy grants, which contains the web certificate (§4.3.3) | run `clan-destiny vault rotate-approle` again (§15.9, §15.10 step 6) | revoke the secret id in OpenBao, then rotate | — |

A rotation of a credential that the master reads at its start changes
the content of a file and not its path. The settings and the unit of the
master thus stay the same, the switch does not reload the master
(§4.1.1), and the rotation includes a restart by hand (§20.4).

**The key tables of the agent are not credentials.** They are where the
public halves of the policy keys are on each machine. Each table comes
from the closure of that machine, so a rotation or a revocation reaches
a host only when the host is deployed. `check-agents` reports the hosts
that are late, the zone tables of the receivers included (§12.10).

| Table | Holds | Read by |
|---|---|---|
| `acceptedKeys` | the `live` versions of the policies that the machine accepts (`acceptedKeysOf`) | §12.4 step 4, the only policy decision (I-7) |
| `integrityKeys`, and `nix.settings.trusted-public-keys` | the key of the upstream cache, `cache.nixos.org-1`, and every `live` and `retired` version of every signed policy (`integrityTrustedPublicKeys`). The value is the same on every deployable machine | §12.4 step 5. They show that the bytes are intact, and they never bind a policy (I-9) |
| `zoneMachines`, on a receiver | the `acceptedKeys` of each machine of the zone | `register-root` (§12.7, I-10) |

The two ssh keys of the signer, the CI git key and the two deploy keys
are rotated with `clan machines update` and not by the pipeline, for the
reason that §12.8 gives for the deploy keys: the deployment that would
carry a new public half is the deployment that the old private half can
no longer make. §20.6 gives the procedure.

## 19.2 Key states

A version of a signing policy key is `live`, `retired` or `revoked`, and
the state decides which of the readers above use it. §7.9 has the table
of what each state means, and `policyKeyVersions` in
`library/nix/ci/ownership.nix` (§15.2) holds the states. A policy that
`policyKeyVersions` does not name has one version, 1, in the `live`
state. The other credentials have no states: each is one value, and its
replacement is its rotation.

## 19.3 Where credentials come from

Every credential is a clan var, with four exceptions. The script of the
generator makes most of them. The toolbelt writes the TLS certificates,
the leaf keys and the credentials of the AppRole into persisted prompts
(§15.8). The exceptions:

- the private keys of the two TLS authorities, which the toolbelt keeps
  in the `pass` store of the operator and which no host holds (§15.7);
- the web certificate, which is in OpenBao and reaches nginx through the
  AppRole (§4.3.3, §15.9);
- the AppRole itself, which is provisioned in OpenBao (§15.9);
- the web session secret, which buildbot keeps in its database (§4.4.6).

Only the module of the host that holds a private half declares its
generator, under `cfg.enable`. Thus a shared generator never puts a
private half on another host (§15.8). The worker password and the CI git
key are the two shared secrets that two hosts hold, and the modules of
both hosts declare them.

## 19.4 Existing credentials this design depends on

| Name | Where it is specified | Why it matters here |
|---|---|---|
| ssh host keys | `clan.core.vars.generators.openssh` (§12.8), and the host table that `nixosModules/ssh.nix` writes to `/etc/ssh/ssh_known_hosts` (§15.12) | every ssh connection of §7.7, §12.8 and §15.12 is checked strictly against them |
| remote-builder client keys | `library/nix/clanServices/remote-builder/default.nix` | each one reaches `nix-builder`, a trusted user of the daemon of the build host, and is thus in the trusted base of the signer (§7.7, §16.5). `ci/clan-signer-store.nix` asserts that the trusted users of that daemon are root and, only when every remote-builder client of the build host is a shared machine, `nix-builder` |
| DNS credential of the certbot instance | `clan-destiny-certbot-vault` (`nixosModules/certbot-vault.nix`, §4.3.2) | issues and renews the web certificate |
| sops age keys | clan-core, per machine and per operator | decrypt every secret var above. The history of the repository keeps retired keys decryptable by the same set (§7.8). §20.15 delivers a rotated age key of a machine |
| clan login passwords | `clan-destiny-user-passwords` in `nixosModules/usergroups.nix` of clan-destiny, the same password on every machine | nginx checks them through the `nginx-buildbot` PAM stack (§4.4.3). They never reach the master, because nginx clears `Authorization` (§4.4.4). §16.28 records the exposure |
