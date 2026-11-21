<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 18. Invariants

This section lists the properties the design guarantees, names the
component and the symbol that enforces each, and names the checks of §17
that test it. It states nothing new: each invariant is specified in the
sections it cites, and this section is the index over them.

There are three families, and an id is never reused:

- **`I-n`, integrity**: which closures can be signed, stored and
  activated, and by whom;
- **`L-n`, liveness**: everything that starts ends, and nothing is lost
  without a report;
- **`K-n`, configuration**: what a rendered table must satisfy before any
  host runs it.

Symbols are named as follows:

- Python symbols are relative to the `clan_destiny` namespace of
  destiny-core: `buildbot.<package>.…` is in
  `library/python/buildbot/<package>/`, and `deploy_agent.…` is in
  `library/python/deploy-agent/`;
- `codebase.…` stands for `buildbot.master.codebases.clan_destiny.…`;
- `toolbelt.…` is the top-level package of `library/python/toolbelt/`;
- Nix paths are relative to `library/nix/` of clan-destiny.

An integrity invariant also names the parties that are outside its
protection. Those are the trusted base of §3.6, §16.6, §16.9 and §16.26,
and each holds against everyone else.

## 18.1 Integrity

| Id | Invariant | Enforced by | Specified in | Checks | Outside its protection |
|---|---|---|---|---|---|
| I-1 | Only an identity granted a reference in gitolite can move it: an owner, `refs/heads/<owner>/…`; the administrator, `wip`; the CI key, nothing | gitolite, from the hand-maintained grants | §14.2, §3.6 | 64 | root on the master's host (§16.26); anyone who can push `wip` (§16.18) |
| I-2 | The signing key is chosen from the reference alone. One reference selects one policy row; that row's live key files are the only ones passed to `nix store sign`; no request field can name a policy or a key | `buildbot.signer.config.Config.select`, `buildbot.signer.serve._sign`, `buildbot.signer.sign.sign` | §7.3, §7.4 step 2, §13.6 | 8, 58, 59 | root on the signer's host (§16.9) |
| I-3 | The signer resolves the reference itself, from the line whose name column is exactly the reference, and never takes a commit from the caller | `buildbot.common.refs.resolve` and `_commit_of`; `buildbot.common.protocol.signer.SignRequest`, which has no commit field and refuses unknown fields | §7.4 step 4, §8.5 | 9, 18, 19 | root on the master's host, through gitolite (I-1) |
| I-4 | A signature covers only the path the evaluator recorded for that machine at the resolved commit, for a machine in the selected policy's set | `buildbot.signer.serve._sign`, `buildbot.signer.build_host.read_record`, `buildbot.common.records.Evaluation.toplevel_for` | §7.4 steps 3 and 5, §7.5 | 9, 50, 72 | the evaluator's account (§16.6); root and trusted users on the build host, a substituter with a trusted key, a sandbox escape (§16.6, §16.9) |
| I-5 | The record and the store a signature is made against are read over connections the signer opens, to a host key it checks, and the caller cannot redirect either | `buildbot.signer.config.BuildHost.ssh_options`, `.store_uri`; `buildbot.signer.store.dispatch`, which accepts exactly `nix-daemon --stdio` and `read-record <commit>` | §7.4, §7.7, §19 | 69, 70, 71 | root on the build host (§16.9) |
| I-6 | No signing-policy private key exists on the build host or the master's host, and the signer's host runs no worker, no master and no evaluator, and activates `admin` alone | `nixosModules/ci/clan-signer.nix` assertions; generators declared only by `clan-signer.nix` (§15.8) | §7.6, §7.7, §7.8, §19 | 31, 73 | root on the signer's host (§16.24) |
| I-7 | A target activates a toplevel only when a signature on it verifies under a live key of a policy that covers the machine. The verification passes `--sigs-needed 1` and `--option secret-key-files ""`, trusts one key per run and consults no substituter, and a signature's name is never read | `deploy_agent.provenance.check_policy_signature`, `_verify_as`, `accepted_keys_for` | §12.2, §12.4 step 4 | 12, 13, 45 | anyone holding a live policy private key (§16.31) |
| I-8 | The toplevel is input-addressed, its store name is `nixos-system-<this machine>-…`, and its `etc/hostname` agrees | `deploy_agent.provenance.check_input_addressed`, `check_name`, `check_hostname_file`; `deploy_agent.protocol._not_a_derivation` | §12.4 steps 2 and 3 | 14, 16, 47 | — |
| I-9 | Integrity keys never bind a policy. The whole closure verifies against the live and retired keys of every signed policy plus `cache.nixos.org-1`, and that set is separate from the policy keys of I-7 | `deploy_agent.config.Config` (`accepted_keys`, `integrity_keys`), `deploy_agent.provenance.check_closure_integrity`; `ci/ownership.nix` `acceptedKeysOf`, `integrityTrustedPublicKeys`; `nixosModules/ci/deploy-agent.nix` `integrityKeys` | §12.4 step 5, §10.2, §7.9, §12.10, §19 | 15, 46, 94 | anyone holding any live or retired policy private key, for dependency paths (§16.31) |
| I-10 | A receiver roots a closure only for a machine of its own zone, and only when that machine's live policy keys verify it. The roots per machine are bounded by the receiver | `deploy_agent.dispatch._register_root`, `deploy_agent.provenance.verify_for_machine`, `deploy_agent.gcroots.register` | §12.7, §10.5 | 25, 54, 55, 85 | — |
| I-11 | Each ssh key carries one power. The master's key may `ping` and `deploy`; the builder's may `ping`, `register-root` and `add-signatures`; the caller key reaches only the signer; the store key reaches only `clan-signer-store`. The key that may activate is not on the build host | forced commands (`authorizedKeyLine`) from `nixosModules/ci/deploy-agent.nix`, `clan-signer.nix`, `clan-signer-store.nix`; `deploy_agent.dispatch.handle`, which checks the `--allow` set | §12.3, §12.8, §7.6, §7.7, §19 | 20, 26, 31, 95 | — |
| I-12 | Only the evaluator's account evaluates pushed code and writes records. `buildbot-worker` evaluates nothing (the vars gate runs inside the evaluation) and cannot write the record store | `nixosModules/ci/clan-evaluator.nix` (account, record directory modes, and the unit environment that keeps configuration out of the account's writable state: `NIX_USER_CONF_FILES`, the XDG pins, and `environment` of `nixosModules/ci/git-credential.nix`); `buildbot.common.peers.check`; `buildbot.evaluator.server.Handler`; `buildbot.common.records.Store` | §8.1, §8.4, §8.6, §11.3, §13 | 11, 20 | an evaluation that escapes, accepted while the administrator is the only pusher (§1.1, §16.6); revisited before an owner is onboarded (§20.3) |
| I-13 | A receiver stores only paths signed by a key it trusts. The builder's gRPC identity has the `write` role, which forces signature checking, no client is trusted, the daemon's account is not a trusted nix user, and the receiver runs no build | receivers' `trusted-public-keys` (`ci/ownership.nix` `integrityTrustedPublicKeys`); `NixRemoteService::AddMultipleToStore` forcing `CheckSigs` and `NoRepair` for `write` (nix-grpc-store, `src/daemon/main.cc:496-502`); `nixosModules/nix-grpc-store.nix`: the one entry of `accessRules`, which gives `write` to the common name `receiver.clientCommonName` (`buildbot-worker`), `roles = [ "scheduler" ]`, which keeps the account out of `trusted-users` and leaves no builder, and `trustClients = false`, which would add the account to `trusted-users` whatever the roles | §10.1, §10.3, §19 | 21, 23, 93 | — |
| I-14 | No cache host holds a signing key | `nixosModules/ci/harmonia.nix`: the assertion that `services.harmonia-dev.cache` sets no `signKeyPaths`, no `signKeyPath` and no `sign_key_path(s)` setting | §10.4 | 92 | — |
| I-15 | The identity buildbot sees comes only from nginx. The header is set on the exact index and cleared everywhere else, `Authorization` is never forwarded, and only `nginx` and the master can open the web socket | `nixosModules/ci/buildbot-master.nix` (`proxyHeaders`, `authHeader`, the runtime directory at 0750); `buildbot.master.auth.ClanUserInfoProvider` | §4.4.4, §4.1, §16.20 | 35, 37, 43 | any account that can open the socket's directory (§16.20) |
| I-16 | Authorisation denies whatever no rule grants. A force grant names its scheduler and exactly one builder, and a rule naming no builder, or a glob, is refused when the configuration is built | `buildbot.master.authz.allow_rules` (the `ROLE_NOBODY` tail), `buildbot.master.authz.ForceSchedulerEndpointMatcher`, `codebase.authz.owner_rules` | §4.5.2, §4.5.6, §4.5.7 | 40, 42, 43 | a compromised master (§3.6), which the signer and the agent bound instead |
| I-17 | A reference that no policy covers is never signed: tags, `main` and unowned prefixes build nothing, and a covered push signs only the machines of its policy | `codebase.tables.SigningPolicies.select`, `codebase.factories.machine.covers` | §14.3, §14.4, §9.4 | 49, 80 | — |
| I-18 | The build host's daemon trusts root, and remote-builder accounts only when every client of theirs is administrator-owned | `nixosModules/ci/clan-signer-store.nix` (the `untrustworthy == [ ]` assertion) | §7.7, §16.5 | 81 | the remote-builder clients themselves, until separate builder hardware (§16.5, §16.6) |
| I-19 | A machine is deployed only on a verdict that its vars are present and current, and a gate that did not run halts its pipeline | `codebase.steps.clan.VarsVerdict`, `codebase.factories.deploy.gate_passed`; `buildbot.vars_gate.gate.check_machine` | §11.5, §11.6, §9.3 | 4, 32, 76 | a compromised master, which can ignore the verdict and deploys stale secrets at worst (§11.3); script edits the hash does not see (§16.30) |
| I-20 | A receiver adds a signature to its copy of a path only when the path is input addressed and in the closure of a toplevel of a machine of its zone, the key name is in the integrity set, and the signature verifies with that key over the fingerprint of the receiver's own copy. Every request is bounded at 4 MiB | `deploy_agent.signatures` (`check_entries`, `add`), `deploy_agent.dispatch._add_signatures`, `deploy_agent.protocol.decode_request` (`MAX_REQUEST_BYTES`) | §12.11, §12.3 | 95, 96 | a compromised build host, which can send only signatures the signer made (§16.31) |

## 18.2 Liveness

| Id | Invariant | Enforced by | Specified in | Checks |
|---|---|---|---|---|
| L-1 | Every step but `Build` has a deadline, and deadlines nest so that the inner party's refusal arrives before the outer one gives up. `Build` has no `maxTime`, because a closure build can take hours: its silence timeout stops a build that hangs, and the loss of the worker connection stops a build on a host that is gone | `nixosModules/ci/clan-evaluator.nix` (`timeouts`: `deadlineSec`, `clientTimeoutSec`, `stepMaxTimeSec`); `clan-signer.nix` (`requestBudgetSec < callerDeadlineSec`); `codebase.factories.machine.SIGN_DEADLINE_SEC`; `codebase.settings` (`copy_max_time_sec`, `activate_max_time_sec`, `register_root_max_time_sec`, `add_signatures_max_time_sec` and `probe_max_time_sec`, the last three above `buildbot.master.constants.ssh.CONNECT_TIMEOUT_SEC`), set from the `deploy.*MaxTimeSec` options of `nixosModules/ci/buildbot-master.nix` | §8.3, §7.6, §9.1, §9.4, §12.6, §12.7, §12.11, §20.17 | 48, 77 |
| L-2 | No build request waits on an absent worker, and an unreachable target is skipped rather than left queued | builder placement: every builder is either on the latent worker, which fails as EXCEPTION when it cannot wake (L-3), or on the master-local worker, which is present while the master is; `codebase.steps.clan.DeployProbe` | §12.6, §9.3 | 34, 83 |
| L-3 | The latent worker attaches or its build ends EXCEPTION. A worker that sleeps disconnects first. An idle worker that does not answer within ten seconds is dropped; one running a build is not asked, and a host that dies mid-build is detected by the kernel's TCP timeout (about fifteen minutes) and its builds end RETRY (§5.1) | `buildbot.master.workers.WolLatentWorker.substantiate`, `.start_instance`, `.wake`; `nixosModules/ci/buildbot-worker.nix` (`conflicts`/`before` `sleep.target`, `buildbot-worker-resume`) | §5.1, §6.5 | 30, 78, 79 |
| L-4 | The build host does not suspend while evaluation, a build, a signature, a copy, an addition of signatures or a root registration runs | `buildbot.master.steps.utils.SleepLockedShellMixin`, `inhibited`; the evaluator's inhibitor around its subprocess (`buildbot.evaluator.evaluate`, setting `inhibit_sleep`) | §6.4 | 27, 28, 29 |
| L-5 | A closure is rooted continuously: by the evaluation's roots until its builds start, by the build's out-link until the copy, and by a receiver root after it, with a temporary root covering the link's creation | `buildbot.master.steps.nix.build.Build` (always runs), `buildbot.evaluator.evaluate.prune_gc_roots`, `codebase.steps.nix.distribute.RegisterRoot`, `deploy_agent.gcroots.add_root` | §9.1, §10.5, §8.6, §20.16 | 6, 7, 24, 25, 88, 90 |
| L-6 | One activation per machine at a time, and a closure superseded by a newer pipeline build is not activated. This holds among the agent's activations; a hand deployment with `clan machines update` bypasses the agent's lock and unit, and is kept apart by procedure (§20.1 step 1) | `deploy_agent.activate.locked`, `unit_name`; `codebase.factories.deploy.machine_lock`; `codebase.steps.clan.Deploy._superseded_by` | §12.5, §12.6, §20.1 | 57, 84 |
| L-7 | An activation runs to completion whether or not the ssh session survives | `deploy_agent.activate.run_unit` (a transient unit without `--pipe`) | §12.5 | 57 |
| L-8 | A forced deployment either activates the signed closure that the newest successful (SUCCESS or WARNINGS) pipeline build of its branch recorded, with that build's verdict, or fails naming why; when newer builds of the branch finished in another state, it ends WARNINGS naming them | `codebase.steps.clan.ResolveDeployInputs` | §12.6 | 51, 52 |
| L-9 | Each record is on disk before it is announced, and every machine asked about is reported or the run is refused | `buildbot.evaluator.server.Handler`, `buildbot.common.records.Store.add`; `buildbot.master.steps.nix.eval.EvalJobs` (completeness check) | §8.6, §8.8, §9.4 | 5, 10, 11, 33, 98, 99, 100, 101 |
| L-10 | Jobs of one run are pairwise independent, or the run fails whole | `buildbot.evaluator.server._violations` | §9.2 | 3, the evaluator's unit tests only. There is no live check: no attribute set of this clan violates the precondition, so a live run cannot produce one, and this is accepted |
| L-11 | A refusal is never read as success. A sign step trusts `sign-done` only under exit 0, and an agent reply is the last sentinel line | `codebase.steps.nix.sign.Sign`; `deploy_agent.protocol.find_result` | §9.4, §12.3 | 50, 82 |
| L-12 | Each moved reference produces exactly one change, and a hook that cannot reach the master never fails the push | `buildbot.changesource.git.Update.to_changes`, `deliver`; `nixosModules/ci/gitolite-hook.nix` | §14.1 | 80 |
| L-13 | A receiver's copy that carries no signature does not stop the pipeline when the build host's copy has the same bytes: the pipeline adds the build host's signatures before the root, and names the repair command when it cannot | `codebase.steps.nix.distribute.AddSignatures`; `deploy_agent.reconcile.reconcile` (the `reconcile-signatures` command); `toolbelt.commands.buildbot.repair_signatures` | §12.11, §20.18 | 94, 97 |
| L-14 | A change of the master unit reaches the master with no step by hand and no failed build. The switch reloads the unit, the master starts only the children that a running build waits for, exits when no build runs, and systemd starts the new unit | `nixosModules/ci/buildbot-master.nix` (`reloadIfChanged`, `ExecReload`, `Restart`, `RestartSec`, `startLimitBurst`, `startLimitIntervalSec`); `BotMaster.cleanShutdown` of buildbot | §4.1.1, §20.4 | 102, 104 |
| L-15 | A run that changes the generation of the master and activates it on the machine of the master is evaluated again, one time, by a master that runs another generation than the one that evaluated it. A run that the installed generation evaluated triggers no evaluation | `buildbot.master.steps.nix.eval.EvalJobs` (`master_evaluating_generation`); `codebase.factories.machine.deploy_trigger`; `codebase.steps.clan.ResolveDeployInputs`; `buildbot.master.steps.generation.Reevaluate`; `codebase.factories.deploy.initialize` and `activated`; `buildbot.master.settings.running_generation` and `read_installed_generation`; `nixosModules/ci/buildbot-master.nix` (`installedGenerationFile`) | §9.6, §12.6, §12.12 | 99, 101, 102, 103, 104 |
| L-16 | An evaluation held for a generation does not start on a master that runs that generation, and does not collapse with a request that is not held, in either direction | `buildbot.master.builders.hold.can_start_build` and `collapse_requests`, given to the `eval` builder by `codebase.builders.initialize` | §9.6 | 3, 102 |
## 18.3 Configuration

| Id | Invariant | Enforced by | Specified in | Checks |
|---|---|---|---|---|
| K-1 | Every Nix-rendered configuration is validated when the host that renders it is built, and refuses an unknown field | the `validate-config` command of each service, run by the `writeConfig` function of its package; the `BaseModel` of `buildbot.signer.config`, `buildbot.evaluator.config`, `buildbot.master.settings`, `deploy_agent.config` and `codebase.tables` (`extra="forbid"`) | §13.1, §4.6 | 1, 2, 3 |
| K-2 | Policy rules are pairwise disjoint; policy names, key names and key paths are unique; each policy's key names and key paths pair one to one | `buildbot.common.refs.overlapping`; `buildbot.signer.config.Config` validators; `codebase.tables.SigningPolicies.cross_check` | §7.3 | 8 |
| K-3 | Every signed policy has a live key version, a revoked version appears nowhere, and the signer, the master and every target read their versions from one list | `ci/ownership.nix` (`policyKeyVersions`, diagnostics `malformedKeyVersions` and `policiesWithNoLiveKey`), reported by `nixosModules/ci/ownership-assertions.nix` | §7.9, §7.10, §19 | 63, 86, 87 |
| K-4 | Every machine has an ownership row and a `system`; every built machine has a receiver; the buildable set fits what the builder declares | `ci/ownership.nix` `diagnostics`; `nixosModules/ci/ownership-assertions.nix` assertions | §3.4, §3.5, §15.2 | 63 |
| K-5 | The deploy agent is enabled exactly on the deployable machines, and on every receiver | `nixosModules/ci/deploy-agent.nix` (`enable` default `isDeployable`, assertion `isReceiver -> cfg.enable`) | §15.2, §12 | 74 |
| K-6 | Service-to-service responses tolerate unknown fields, and requests refuse them; a record without a verdict reads as a gate that did not run | `buildbot.common.wire.Request` (`forbid`) and `Response` (`ignore`); `deploy_agent.protocol._Request` and `_Result`; `buildbot.common.protocol.evaluator.JobRecord.vars`, whose default is `VARS_ABSENT` | §8.7, §12.3, §20.2, §7.5 | 91 |
| K-7 | A missing public key fails the evaluation of every machine that reads it, and never degrades to an empty key list | `ci/ownership.nix` `publicKeyOf` (a `throw`) | §7.8, §16.23, §15.8 | 60, 61 |
| K-8 | The machine of the master has a row in the ownership table, so that the deployment of that machine is found by its name | `nixosModules/ci/buildbot-master.nix` (the assertion on `machineName`) | §4.6 | 105 |

## 18.4 Accepted exposures against invariants

Each exposure of §16 either bounds an attacker by an invariant, or
concedes one.

| §16 | Bounded by | Concedes |
|---|---|---|
| 16.1 replay | I-2, I-4, I-7: only genuine closures for this machine | freshness: no invariant orders closures |
| 16.2 refusal to deploy | — | that anything is deployed at all |
| 16.3 command execution on the builder | I-6, I-11, I-12 | — |
| 16.4 roots on a receiver | I-10 | disk |
| 16.5 trusted nix user | I-7 on targets | I-4 on the build host (I-18) |
| 16.6 the signer believes the evaluator and the store | I-3, I-5 | I-4 against the parties it lists |
| 16.7 one git credential | — | read access only |
| 16.8 moved reference | I-3, I-4 | the build that raced |
| 16.9 one uid holds the roster | I-2, I-6 | the roster, to root on the signer's host |
| 16.10 a revoked key honoured | K-3 | until each machine activates |
| 16.11, 16.30 gate | I-19 | build of a machine that fails; script edits |
| 16.12, 16.13, 16.14 | L-1, L-4 | a redundant build; copy time; a short suspend window |
| 16.15–16.17 owners | I-7, I-8 | reading the branch; resources; root on their own machine |
| 16.18, 16.26 `wip` and gitolite | I-1 | every integrity invariant, to whoever can move `wip` |
| 16.19–16.21, 16.28 web | I-15, I-16 | an hour of bearer token; read access; password guessing through other services, and a lockout |
| 16.22 deploy key from anywhere | I-7, I-11, I-20 | timing of a legitimate activation |
| 16.23 missing key var | K-7 | the whole fleet's evaluation, loudly |
| 16.24 the signer's host | I-6 | the roster, to that host's root |
| 16.25 signer unreachable | L-11 | every signature while it lasts |
| 16.27 CI deploys its own hosts | L-6, L-7, L-14 | recovery by hand (§20.1) |
| 16.29 stack overflow | L-9 | the whole run, for one machine's overflow |
| 16.31 a leaked key vouches fleet-wide | I-7 (it binds no policy outside its own) | I-9 for dependency paths |
| 16.32 version skew | K-6, L-14, L-15 | a breaking protocol change, until delivered by hand (§20.2); older code on the master while it drains |
| 16.33 a held scheduler queue | I-13 | a receiver daemon's memory and idle exit |
| 16.34 owner priority | I-16 | the order of the queue |
| 16.35 zone cache unreachable | L-11 | every deployment to its zone while it lasts |
| 16.36 a copy that differs | I-9, L-11 | the closures that contain the path, until the copy is replaced |
| 16.37 a drain holds back new builds | L-14, L-16 | every new build, until the longest running build ends |
| 16.38 PostgreSQL stops the master | L-7, L-15 | the running builds, which end in RETRY and run again |

## 18.5 Checks that test no invariant

Checks 1–3 are the build and type gates under K-1. The following test
mechanics rather than an invariant, and are listed so that their absence
from the tables above is not read as an omission:

- 22: substitution on the destination;
- 36: the master's start-up on a missing socket directory;
- 38, 39: the PAM allowlist and the `login` role;
- 41: builder names;
- 44: name resolution and the certificate;
- 53: an owner re-driving a run;
- 56: harmonia restart;
- 62: the inventory helpers of `library/nix/inventory.nix`;
- 65–68: framing bounds;
- 75: the generation of the vars from an empty vars directory;
- 89: records of deleted branches.
