<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 11. The vars gate

This section specifies when a machine's generated vars are current
enough for the pipeline to deploy it, and what the pipeline does when
they are not.

The gate is the package `clan_destiny.buildbot.vars_gate` (destiny-core,
`library/python/buildbot/vars-gate/`): `gate.py` holds the Nix
expression and the rules, `cli.py` the operator's command. The evaluator
(§8) is its caller in the pipeline.

## 11.1 What makes vars stale

A generator is up to date when every file exists in its store, the
recipient set of each deployed secret matches the recipients implied by
the symlinks, and the validation hash on disk matches the one computed by
Nix.

The hash is `hashString "sha256" (toJSON validation)`, the default of
clan-core's `validationHash`
(`modules/clan/export-modules/generic-generator.nix:118-130`), and is
stored at `vars/<rel_dir>/.validation-hash`. `rel_dir` is
`shared/<generator>` when `share` is set, otherwise
`per-machine/<machine>/<generator>`: `files.<name>.rel_dir`
(`nixosModules/clanCore/vars/interface.nix:74-80`), which must agree with
`GeneratorId.rel_dir()` at `clan_lib/vars/_types.py:121`. The gate reads
that attribute from Nix rather than recomputing it, so the rule stays in
one place. The one exception is a generator with no files, which has no
attribute to read and still has a directory for its hash: for it
`gate.generator_dir` applies the same rule itself.

## 11.2 Why a build does not prove it

`nix build .#nixosConfigurations.<m>.config.system.build.toplevel`
succeeds on a machine whose secrets are missing. A secret whose file is
absent on disk is silently filtered out of `sops.secrets` by clan-core's
`mapGeneratorsToSopsSecrets`
(`nixosModules/clanCore/vars/secret/sops/generators-to-sops.nix:72`), and
its consumer receives the fallback path `/no-such-path` from
`files.<name>.path` (`nixosModules/clanCore/vars/secret/sops/default.nix:36`).
Only a missing public var can break evaluation, and only if something
forces `.value` (`vars/public/in_repo.nix:19-27`).

The gate is therefore a separate check and not a by-product of the build.

## 11.3 Where it runs, and what it reads

The gate runs inside the evaluation, and evaluates nothing of its own.
Its metadata is a Nix expression (`gate.guarded_metadata`) that the
evaluator attaches to each machine's toplevel in nix-eval-jobs'
`--select`, and `--apply` returns it as that job's `extraValue` (§8.3):
it comes out of the same evaluation, the same worker and the same memory
budget as the closure, at the cost of serialising a configuration that
worker has already forced. The rules are then applied by the evaluator's
Python (`gate.check_machine`, called from `Handler._verdict` of the
evaluator's `server.py`), to that metadata and to the files under the
store path of the evaluated source (§8.5), for each machine as its
record arrives, so the record carries the machine's verdict (§8.7) and
the pipeline it triggers has that verdict from the start; the deployment
at the end of that pipeline is conditioned on it (§11.6).

Invariants: I-12 (§18).

Both of what it reads are of the commit the evaluator resolved: the
metadata is evaluated from the same flake reference as the closure, and
the files are that flake's source. So the gate and the evaluation cannot
disagree about what the configuration says. There is no working tree to
keep current on any host, and the master never holds a copy of the
repository.

**The metadata is guarded.** It is evaluated inside the machine's own
job, so an error in it would turn that job into an error line and lose
the machine's closure for a fault in its vars. The expression is
therefore wrapped in `builtins.tryEval (builtins.deepSeq m m)` and gives
`{ ok = true; value = …; }` or `{ ok = false; }`, and a `throw` or a
failed `assert` anywhere in the metadata becomes "the gate did not run"
for that machine, with its closure still evaluated, recorded and
announced. `tryEval` catches nothing else: any other evaluation error in
a machine's generators (a missing attribute, a type error) is not
catchable in Nix, and surfaces as that machine's error line, the same
way an error in its toplevel does. Every field the expression keeps is a
string, a boolean, a null or a list of strings, so serialising it cannot
fail on its own.

The metadata is read from `nixosConfigurations.<machine>.config`, the
configuration the closure comes from, and not from clan's
`clanInternals.machines.<system>.<machine>`. The second is the machine's
configuration re-instantiated with the evaluating host's packages
(clan-core, `modules/clan/module.nix:101-116`), which is what generating
needs; checking needs the configuration that is deployed.

The comparison across machines is made once the run is complete. A
shared generator can only be compared by a run that sees every machine
that declares it, so the evaluator keeps each machine's metadata and
compares the shared generators when nix-eval-jobs has finished
(`gate.shared_generator_conflicts`). A conflict travels on
`evaluate-done` (§8.7) and the evaluation step reports it as WARNINGS,
in a `vars` log; it blocks no trigger (§11.5).

The evaluator runs it under its own uid, in the environment of §8.4. A
compromised master can ignore its verdict, and that grants nothing. A
master that lies about the gate is a master that refuses to deploy or
deploys a machine with stale secrets; the first is already accepted
(§16.2), and the second is a broken machine and not an escalation,
because every check the agent makes is unaffected (§12.4).

`clan-destiny-vars-gate` is also a command, for an operator:

    clan-destiny-vars-gate --source <store path of the flake source> \
      [--flake <flake reference>] --machine <machine> [--machine …] \
      [--timeout <seconds>]

It is the same rules against a flake and the store path of its source,
with an evaluation of its own (`gate.read_metadata`), `nix eval --json
--no-update-lock-file --no-use-registries '<flake>#nixosConfigurations'
--apply …`, unguarded. `--flake` defaults to `path:<source>`; pass the
commit's own flake reference to evaluate exactly what the pipeline
evaluated. `--timeout` bounds the evaluation and defaults to 1800
seconds. The machine names go into the `--apply` expression without
escapes, so the caller gives only valid machine names. The command
prints a JSON object that maps each machine to its problems, a conflict
between machines on each machine it involves; it exits 0 when it
produced verdicts, whatever they say, and non-zero, printing nothing on
standard output, when it could not run. `--source` must be an existing
directory: a wrong path would otherwise read as an empty tree and report
every machine as broken.

## 11.4 The gate needs no key material

With the sops backend the check reads file existence, parses the sops JSON
header for `sops.age[].recipient` and `sops.pgp[].fp`, resolves the
recipient symlinks, and reads the validation hash. clan's own check has
the same property: no code path of it reaches `sops_run`, the only
function that runs the `sops` binary (clan-core,
`pkgs/clan-cli/clan_cli/secrets/sops.py:236`); `get_recipients` parses the
header (`:594-610`), and `collect_keys_for_path` reads public key files
and symlinks (`clan_cli/secrets/secrets.py:139-149`). With an empty
`GNUPGHOME`, an absent age key file and an empty keyring, `clan vars
check` passes for every machine of the clan, and `strace -f -e execve`
shows only `nix` being executed.

The gate itself imports nothing of clan and runs no program: the rules
are file reads and JSON parsing, and the only subprocess of the package
is the `nix eval` of the operator's command.

No sops key therefore exists on the master or on the builder, which is
what §16.2 relies on.

## 11.5 The rules

Invariants: I-19 (§18).

The metadata comes from the evaluation of §11.3
(`gate.metadata_expression`): each machine's
`clan.core.sops.defaultGroups`, an empty list when the option is absent,
and its `clan.core.vars.generators` reduced to what the rules need:

    g: builtins.mapAttrs (n: x: {
        inherit (x) share validationHash dependencies;
        prompts = builtins.mapAttrs (pn: p: {
          inherit (p) name persist description type;
        }) x.prompts;
        files = builtins.mapAttrs (fn: f: {
          inherit (f) secret deploy neededFor; relDir = f.rel_dir;
        }) x.files;
      }) g

For each generator, with `D = <source>/vars/<relDir>` (clan's own rule for
a generator with no files):

1. each file exists: `D/<file>/secret` when `secret`, otherwise
   `D/<file>/value`;
2. when `validationHash` is not null, `D/.validation-hash` exists and its
   stripped content equals it. When it is null, `D/.validation-hash`
   must not exist. That is what `hash_is_valid` encodes
   (`clan_lib/vars/_types.py:400-409`, constant at `:19`). A hash file
   that cannot be read is a problem of the generator, not an error of
   the gate;
3. for each deployed secret, the machine is a recipient: one of the
   keys in `sops/machines/<machine>/key.json` is in the sops header. A
   machine with no key there is reported once, because nothing can be
   encrypted to it;
4. for each deployed secret, the recipient set parsed from the header
   equals the set clan intends: the members linked from `machines/`,
   `users/` and `groups/*/{machines,users}/` under `D/<file>`, and the
   members of the machine's default groups under `sops/groups/`. Only
   symlinks that resolve into a folder of the same kind count, as in
   clan's `collect_keys_for_type` (`clan_cli/secrets/secrets.py:109-136`).
   A missing recipient and an extra one are two problems, each naming
   the keys. `deploy` defaults to true
   (`nixosModules/clanCore/vars/interface.nix:82-88`). A header that
   cannot be read or is not JSON is one problem for that secret;
5. `sops/secrets/<machine>-age.key/secret` exists, because
   `sops.age.keyFile` is conditional on it
   (`nixosModules/clanCore/vars/secret/sops/default.nix:52`);
6. no deployed file is `neededFor = "activation"` or `"partitioning"`.
   Those are uploaded by `clan machines update` before activation or
   written before the system exists, and a switch does neither, so a
   machine that declares one is not deployed by this path at all and is
   deployed with `clan machines update` instead.

Rules 3 and 4 are clan's two recipient tests, in `vars_status`
(`pkgs/clan-cli/clan_lib/vars/check.py:82-116`). clan applies the first,
`SecretStore.machine_has_access`
(`pkgs/clan-cli/clan_lib/vars/secret_modules/sops.py:109-126`), to shared
generators only, and the second, `health_check` through
`SecretStore.needs_fix`
(`pkgs/clan-cli/clan_lib/vars/secret_modules/sops.py:360-390`), to every
other secret. The gate applies both to every deployed secret,
shared or per machine, which is stricter in one case: a per-machine
secret encrypted to neither the machine nor its symlink passes clan and
is undecryptable on the target. Rule 1 asserts presence positively, for
the reason given in §11.2.

The case rule 3 exists for is the commonest stale state there is: a
machine that starts declaring a shared generator nobody regenerated.
Its header and its symlinks still agree, so rule 4 passes, and the
machine is in neither.

A shared generator is compared across machines. A shared generator has
one set of files for the fleet, so two machines that define it
differently cannot both be current: the hash on disk can match only one
definition. clan raises on that (`clan_lib/vars/generator.py:295-297`),
comparing the files, the prompts, the dependencies and the validation
hash and leaving out each file's owner, group and mode, which describe
one machine's copy. The gate compares the same fields, less each
prompt's display options, over every machine of the evaluation, once the
evaluation is complete, and names every machine that declares a
conflicting generator, grouped by definition, because which definition
is right is not decidable from here. In the pipeline it is a warning on
the evaluation and not a verdict on a machine (§11.3): the comparison is
complete only after machines have been triggered, and a machine whose
definition has a validation hash that the files on disk do not match
already has that in its own verdict, by rule 2.

Flake-level generators are not checked. Their validation hash is hardcoded
to `"abc"` in clan-core (`clan_lib/vars/generate.py:435`), so no check of
them would mean anything.

## 11.6 What a failure does

A machine whose gate finds problems is not deployed. It is still
built, signed and copied, because a build proves the closure evaluates
and compiles, and because the failure is in the secrets and not in the
code (§16.11). The gate reports WARNINGS and not FAILURE, so the
distinction is visible in the web interface without turning a secrets
problem into a red build.

Invariants: I-19 (§18).

The verdict travels as three build properties. The evaluation step
copies them from the record onto the machine's trigger
(`EvalJobs._trigger`): `clan_gate_ok`, true when the gate ran and found
nothing; `clan_gate_report`, the list of problems; and
`clan_gate_error`, the reason the gate did not run, or none. The
machine's pipeline has a step that runs no command, `clan-vars-gate`
(`VarsVerdict`, in the master's `codebases/clan_destiny/steps/clan.py`),
which reports problems as WARNINGS with a `gate` log. It runs also after
an earlier step failed, because the verdict is about the evaluated tree
and not about the closure. The deployment trigger that follows passes
`clan_gate_ok` on; it runs when the closure is signed and does not read
the verdict. The deployment build then skips its deploy step unless the
target is online and `clan_gate_ok` is true, with false as the default
of both, so the reason is shown on the deployment build. A forced
deployment takes the verdict of the pipeline build it adopts the closure
from (§12).

**A gate that could not run at all is a different outcome, and it stops
the pipeline.** A verdict is what the deployment is conditioned on, and
its condition is false on a missing property, so a trigger fired without
one produces a deployment that skips its own activation and reports
success having done nothing. The record therefore carries one of two
things: a list of problems, possibly empty, or the reason the gate did
not run, which is a `throw` in the machine's generators or files under
the source that could not be read. A record with neither, from an
evaluator older than its reader, decodes as a gate that did not run
(§8.7). The `clan-vars-gate` step fails with that reason in its `gate`
log, and halts the build before the deploy trigger, on a reason or on a
pipeline triggered with no verdict at all.

A gate that did not run for a machine is reported on that machine
alone, and its record still stands: what the gate decides is whether a
deployment follows, not whether the closure was evaluated, built or
signed.

## 11.7 The validation prerequisite

`validation` defaults to null, and null means never stale: the hash is
null in Nix when `validation` is
(`modules/clan/export-modules/generic-generator.nix:126-128`), and
`hash_is_valid` returns true when the hash is null in Nix and absent
from disk, which clan-core keeps for generators written before the hash
existed (`clan_lib/vars/_types.py:400-409`). Rule 2 of §11.5 therefore
tests only the generators that set `validation`: those of clan-core
that do, for example `openssh-cert`
(`clanServices/sshd/default.nix:165`). No generator that clan-destiny
defines sets it. For every other generator rule 2 reduces to "no stale
hash file".

`validation` is populated by kind:

- **script driven and parameterised** (certificates, per-service
  accounts): every Nix-level input that the script interpolates goes in,
  as an attribute set. The type rejects lists, so a set-like value is
  written `lib.genAttrs xs lib.id`. This matches clan-core's own use
  (`clanServices/pki/default.nix:101`, `clanServices/admin/ssh.nix:80`);
- **script driven and unparameterised** (`ssh-keygen -t ed25519`): null.
  There is no input to invalidate, and a change would churn the key. The
  generator of the git credential (§8.5) is of this kind;
- **prompt driven**: null. The input is a person, and a hash would force a
  re-prompt after an unrelated edit;
- **prompt driven and script parameterised**: the Nix-level inputs go in,
  and the prompt does not. `postfix-relay` is the only generator of this
  kind in the clan (`library/nix/nixosModules/postfix-relay.nix`).
  Its script interpolates `relayHost`, `relayPort` and `relayUsername`
  into the credentials file it writes, so a change to any of the three
  leaves a file naming the previous relay. The generator sets no
  `validation`, so no rule of §11.5 detects that change. The objection
  that applies to a prompt-driven generator does not apply to it: the
  prompt sets `persist = true`, and a persisted prompt is answered from
  its stored value rather than from the operator
  (`clan_lib/vars/generate.py:84-100`), so a hash forces a regeneration
  and not a re-prompt. The password is not an input in this sense and
  stays out of the hash: it comes from the prompt store, not from Nix,
  so including it would make the hash change when the secret rotates and
  not when the configuration does.

Most other generators of clan-destiny are prompt driven, so they stay
null. In `library/nix/nixosModules/`: the certbot DNS credentials and
AppRole (`clan-destiny-certbot-vault` in `certbot-vault.nix`), the nginx
AppRole (`clan-destiny-nginx` in `nginx.nix`), the OpenBao TLS material
(`clan-destiny-vault` in `vault.nix`), the backups credentials and
per-job passwords (`clan-destiny-backups` and
`clan-destiny-backups-common` in `backups.nix`), the UDM password
(`clan-destiny-udm-reconcile` in `udm-reconcile.nix`) and the grafana
administrator password (`clan-destiny-monfree` in `monfree.nix`).

The hash covers only the generator's own `validation`. There is no
chaining (`clan_lib/vars/check.py` adds no dependents, unlike
`clan_lib/vars/graph.py`'s `add_dependents` on the generate path), so a
generator that must follow its dependency folds that dependency's
`validationHash` into its own `validation`.

**An edit to a script is not an input.** A script whose interpolated
inputs are unchanged and whose body changed (`-t ed25519` to `-t rsa`,
a new file format) leaves the old files in place, and no rule detects
it. Hashing the script would detect it and would also change the hash on
every nixpkgs bump of the script's `runtimeInputs`, which regenerates
keys for nothing. The convention instead is a version the author bumps:
a script-driven generator whose output depends on its script carries
`validation.version = <n>` beside its other inputs, and the change that
edits the script increments it. A bump that is forgotten goes unreported,
and §16.30 records that.

## 11.8 Why the clan command line is not used for anything else

The `clan machines update` command runs
`run_generators(all_machines, full_closure=False)` before deploying
(clan-core, `clan_cli/machines/update.py:210`), and `run_generators` ends
by calling `fix()` over every shared generator
(`clan_lib/vars/generate.py:357`), which can re-encrypt secrets and commit
to the checkout. The `clan machines build` command does the same
(`clan_cli/machines/build.py:102`). Neither is acceptable from continuous
integration: both need a key, and both write to the repository.

The library function underneath, `run_machine_update`
(`clan_lib/machines/update.py:569`), runs no generator and only uploads
secrets (`:612`), so the generator step belongs to the command-line
wrapper and not to the library. That function is still unusable here,
because it builds on `build_host`, which is null for every machine of this
clan, so it would build on the target. That is the opposite of this
topology.

Only `clan machines install` runs generators on its own
(`install.py:94`). Nothing therefore keeps vars fresh implicitly, and the
gate is the only thing that reports staleness.
