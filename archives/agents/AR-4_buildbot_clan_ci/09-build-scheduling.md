<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 9. Build scheduling

This section specifies how a push becomes builds: what the cache status
gates, why the machines of a run need no order, which builders exist, how
the evaluation step turns its records into pipelines, where a pipeline
stops, and how a run that changes the master is evaluated again.

The code is in destiny-core, in the package
`library/python/buildbot/master/clan_destiny/buildbot/master/`. In this
section, `steps/nix/`, `steps/utils.py`, `steps/generation.py`,
`builders/hold.py`, `settings.py` and `constants/` are relative to that
package. `factories/`, `schedulers/`, `tables.py`, `constants.py`,
`builders.py` and `authz.py` are the modules of its subpackage
`codebases/clan_destiny/`, which is the clan-destiny codebase.

## 9.1 What `cacheStatus` decides, and what it does not

`--check-cache-status` adds `cacheStatus`. It is `local` when every output
is valid in the store, `cached` when the missing outputs are all
substitutable, and `notBuilt` otherwise (nix-eval-jobs, `src/drv.cc:238`,
`src/cache-status-resolver.cc:135`).

Invariants: L-1, L-5 (§18).

Validity and substitutability are queried against the **build store**, so
the value describes the store of the builder and the substituter list of
the daemon, not those of the invoking user (§5.4). Derivations are read
from the eval store while validity is queried against the build store,
which is why the two stores must agree about what exists.

**It gates no step.** The pipeline uses it for two things only: the `jobs`
log of the evaluation step reports it for each machine, and the
independence check of the evaluator (§9.2) reads the arrays that come with
it.

The build runs whatever the value is. `nix build --out-link` is what
roots a closure on the build host from the build to the copy (§10.5), and
the host collects garbage whenever its free space runs low (§5.4), which
deletes every unrooted path whatever its age. A closure that the
evaluation found `local` is therefore one that the dropped out-links of
the previous pipeline left unrooted. If the pipeline did not build it,
the closure would have no root while it is signed and copied, during the
time in which the builds of the other machines fill the disk. For a
closure that is present, the build costs a validity query and a symlink.

`Build` (`steps/nix/build.py`) runs
`nix build -L --option keep-going true --out-link out-links/result '<drvPath>^*'`.
It is the one step of the pipeline with no `maxTime` (L-1, §18): a
closure build can take hours, and no deadline that is short enough to be
useful is long enough for the longest build. Two things stop it instead.
Its silence timeout, the twenty minutes of buildbot, stops a build that
hangs, because `nix build -L` prints as it goes. The loss of the worker
connection stops a build on a host that is gone (§5.1).

The store of a receiver is independent of the store of the builder. A
closure that the builder already holds can be absent from its zone cache,
and a closure that was built outside this pipeline carries no signature
that this fleet accepts. Signatures are a set, so a second signature by
the same key is harmless (§7.5), and `nix copy` decides for itself what
to transfer by asking the receiver (§10.2). The root registration has to
occur in each case, or the next collection of the receiver deletes the
closure and, with it, the entry of that machine in the cache (§10.5).

One condition does gate steps, and it answers a different question. The
signing policy of the pushed reference decides whether this machine is
signed at all, and the copy, the signature repair, the root registration
and the deployment follow the signature (§9.4). The policy asks "can
this reference deploy to this machine". A machine that reports `local`
is signed when its policy covers it, and a machine that was built from
nothing is not signed when its policy does not cover it.

`CacheStatusResolver::resolveWanted` treats an unreachable substituter
as a miss (nix-eval-jobs, `src/cache-status-resolver.cc:159`), which
turns `cached` into `notBuilt`. Only the log reads the difference
(§16.12).

## 9.2 Ordering within a run, and the precondition for not ordering

Invariants: L-10 (§18).

Each job is triggered when its record arrives (§9.4), in no particular
order. That is correct only while the jobs of a run are **pairwise
independent**: for every job,

    neededBuilds      ∩ {drvPath of every other job} = ∅
    neededSubstitutes ∩ {outPath of every other job} = ∅

The two arrays hold two kinds of path: `neededBuilds` lists the
derivations still to build, and `neededSubstitutes` lists the outputs
still to fetch, so each is compared with its own kind. Both are empty for
a job whose outputs are present, which is harmless: the order matters
only for a sibling that the dependent build would wait on or build twice,
and a present sibling is neither.

The jobs of this codebase are one toplevel for each machine, and a NixOS
system closure never references the toplevel derivation of another
machine. The intersection is thus empty for every pair, and there is
nothing to order.

That is a property of the evaluated attribute set and not of the step, so
it is **asserted and not assumed**. When a record arrives, the
**evaluator** checks it against the records that it already saw, in both
directions: whether the new job needs a sibling, and whether a sibling
needs the new job. The first direction is found before the new job is
announced. The second cannot be, because that sibling already builds.

The check is in the evaluator and not in the step because it reads
`neededBuilds` and `neededSubstitutes`. These are most of a
ninety-kilobyte record, and they stop at the evaluator for that reason
(§8.7). The check is their only reader.

A violation stops the evaluator from announcing more jobs and ends the
stream as a failure, which fails the whole run. The assertion reports a
broken precondition. It does not repair the order of the builds that
already started, and a run that fails it is not trustworthy.

An attribute set that has dependencies between its jobs needs a different
trigger: buffer to `evaluate-done`, sort with
`graphlib.TopologicalSorter`, trigger the jobs whose remaining dependency
set is empty, wait for the first completion and compute again, and send
the transitive dependents of a failed job to a dummy builder. buildbot-nix
implements that (`build_trigger.py:314-358`, `:748-758`), and that is
where to start. It is not implemented here, because no attribute set of
this design needs it.

## 9.3 Builders

Builders are static for each reconfiguration.
`BotMaster.reconfigServiceBuilders` compares `new_config.builders` by
name (buildbot, `buildbot/process/botmaster.py:399`), and no data API
call adds a builder. The machine list, the zone of each machine, the
owner of each machine and the buildable set are therefore resolved when
`codebases.initialize()` runs, from the two tables that Nix writes
(§4.6): the ownership table and the signing policy table. A change to
one of them is a reconfiguration. The master runs the new tables after
the deployment of its host drains it and starts it again (§4.1.1).
Until then, a push whose commit has another machine list is evaluated
with the old list, and the evaluation step reports the difference
(§9.4). The run that deploys the new tables to the master host is
evaluated again by the master that runs them (§9.6).

Invariants: L-2, I-19 (§18).

`codebases/clan_destiny/__init__.py` `initialize()` first calls
`tables.SigningPolicies.cross_check()`, which reads the two tables and
makes sure that each machine of a policy has a row in the ownership
table. A table that is missing or not valid raises `tables.Error`, the
reconfiguration fails, and the master keeps its previous configuration.

Each table is read one time for each path. `tables.Ownership._get` and
`tables.SigningPolicies._get` are memoised on the path of the file, and
so is the settings file of the codebase (`settings._read`). A
reconfiguration that runs `initialize()` again in the same process does
not open these files again. It does not have to: Nix writes the three
files into the store, so a table that changed is a different path, and a
path that did not change names a file that cannot have changed.

A new table reaches the master through a new generation of its unit. The
unit gives the path of the master settings file in
`CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS`. That file names the settings
file of the codebase, which names the two tables
(`tables.ownershipPath`, `tables.signingPoliciesPath`).

`SIGHUP` is a reconfiguration in the running process and not a restart.
The handler that `BuildMaster.startService` installs calls
`BuildMaster.reconfig` (buildbot, `buildbot/master.py:304-310`), which
executes `master.cfg` again on a thread of that process (`:452-454`, and
`execfile` at `buildbot/config/master.py:106`). The environment of the
process does not change, so a `SIGHUP` on its own runs the configuration
against the same files. The memoisation on the path makes that a property
of the deployment, and not a precondition of this code.

All the builders are in the buildbot project `clan-destiny`
(`constants.PROJECT`).

| Builder | Worker | Purpose |
|---|---|---|
| `eval` | the worker of the build host | §8, the whole fleet. Its `canStartBuild` and `collapseRequests` hold the evaluation of §9.6 |
| `build-<machine>` | the worker of the build host | the pipeline of one machine |
| `deploy-<machine>` | the master-local worker | §12 |
| `eval-failed` | the master-local worker | §8.9 |

`builders.initialize()` yields them. `build-<machine>` and
`deploy-<machine>` exist for each machine that
`tables.Ownership.built()` yields, that is, each row with
`buildable = true`. The build host is `wks-sfo-wintermute`
(clan-destiny, `library/nix/ci/ownership.nix`, `buildHost`).

A build request for a builder without a connected worker stays in the
queue, and nothing cancels it. The master-local worker is always
connected, so a deployment always starts, and the deployment then finds
out whether the target is on (§12).

**One evaluation builder, for the whole fleet.** A builder for each
machine, `eval-<machine>`, would exist only to limit the force button of
a machine owner around the authorisation behaviour of §4.5.6. With one
ungated evaluation builder, there is nothing about the builder to limit:
evaluation is not a capability, and the capabilities after it, signing
and deploying, are enforced by the signer and the target, not by the
builder that ran (§8.2).

What is limited instead is the **reference**, because the reference
selects the signing policy, and so the key. Each owner gets a force
scheduler on this one builder, whose branch parameter accepts the prefix
of that owner and nothing else. The authorisation rule names that
scheduler and not the builder (§4.5.6, §14.5). That scheduler is also how
an owner starts again a run that stopped partway: the evaluation gives
the derivation path, the output path and the vars verdict that a machine
pipeline uses, so there is no shorter entry point into a pipeline. The
pipeline builders have no force scheduler for this reason.

One builder also keeps the builder list of the push scheduler static.
Evaluation builders for each machine would need a list that is rendered
for each push. `builderNames` is renderable (buildbot,
`schedulers/base.py:57`, rendered at `:470`), but a renderable list has
costs that are not local: `config/master.py:930-932` skips the "unknown
builder" check for a renderable, and `:911` calls
`unscheduled_buildernames.clear()`, which disables the "builder has no
scheduler" check **for the whole master**. At `base.py:478-480`, a
rendered name that matches no builder is dropped with no message, which
leaves a buildset with zero build requests. The push scheduler therefore
names one static builder, and the two checks stay on for every builder of
the master.

`build-<machine>` is the whole pipeline of one machine
(`factories/machine.py`). Its steps, in order:

| Step | Class | Condition |
|---|---|---|
| `nix-build` | `steps.nix.Build` | always |
| `nix-sign` | `codebases.clan_destiny.steps.nix.Sign` | skips when the policy of the reference does not cover the machine |
| `nix-copy` | `codebases.clan_destiny.steps.nix.Copy` | `doStepIf = signed` |
| `nix-add-signatures` | `codebases.clan_destiny.steps.nix.AddSignatures` | `doStepIf = signed` |
| `nix-register-root` | `codebases.clan_destiny.steps.nix.RegisterRoot` | `doStepIf = signed` |
| `nix-drop-out-links` | `steps.nix.DropOutLinks` | `alwaysRun` |
| `clan-vars-gate` | `codebases.clan_destiny.steps.clan.VarsVerdict` | `alwaysRun` |
| trigger of `deploy-<machine>` | `buildbot.steps.trigger.Trigger` | `doStepIf = signed` |

There is no separate `sign` or `copy` builder. `signed`
(`codebases/clan_destiny/steps/nix/sign.py`) is true when the sign step
set the property `nix_signed_by`.

The vars gate itself is not a step of the pipeline. The evaluator runs it
one time for each evaluation, for the whole fleet, against the tree that
it evaluated (§11.3), and each record carries the verdict of its machine.
The evaluation step gives it to the pipeline of that machine as three
properties: `clan_gate_ok`, `clan_gate_report` and `clan_gate_error`
(§9.4). The `VarsVerdict` step runs no command. It reports the verdict
that it got: stale vars give WARNINGS, and a verdict that is absent, or
that says the gate did not run, gives FAILURE and halts the pipeline. The
step is after the removal of the out-links and before the deploy trigger,
because it decides whether that machine is deployed (§11.6) and decides
nothing about the build of its closure.

The trigger carries the verdict as a property and does **not** test it.
It has `waitForFinish = False` and `updateSourceStamp = False`, and it
sets `clan_machine`, `clan_zone`, `nix_out_path`, `nix_commit`,
`clan_gate_ok`, `master_evaluating_generation` (§9.6) and
`clan_source_build` (the number of this pipeline build) on the
deployment. The condition is the `doStepIf` of the deploy
step itself, which is what "skipped by its own condition" means in
§11.6. A skipped step leaves a readable row that says that a machine was
not deployed and why. A build that is not triggered leaves nothing.

The trigger does test the signature, which is the one thing that it
cannot leave to the deployment: there is no closure to deploy. A machine
outside the policy of the pushed reference was built and deliberately
not signed. A deployment of it could only end with the target refusing
an unsigned toplevel, and the row that explains it is already in this
same build, at the sign step. The steps of a machine always run
together, in one place, on one worker, and a row in the web interface is
the progress of one machine from derivation to cache.

`deploy-<machine>` holds the master lock `deploy-<machine>` exclusively
for its whole build (`factories/deploy.py`, `machine_lock`), so only one
deployment of a machine runs at a time, from a pipeline or from a force
button.

`build-<machine>` and `deploy-<machine>` are for each machine because
stop and rebuild are scoped by builder name, and that is the only
granularity that the endpoint matchers of buildbot give for those two
actions: unlike force, neither has a scheduler to name. `eval` is not
for each machine because no action on it is scoped by builder
(§4.5.6). buildbot matches a builder name with `fnmatch`, so a builder
name must not contain a glob character.

Every builder names a project, so `c['projects']` carries a
`buildbot.process.project.Project` for the codebase
(`codebases.projects()`). A `BuilderConfig(project=…)` that names a
project absent from that list is refused when the configuration is
built, with "uses unknown project name" and nothing else. The check is
in the configuration layer and no type checker finds it, which is why
the offline check of §4.6 builds the whole configuration.

Each builder that a build triggers has its own `Triggerable` scheduler,
with that one builder in `builderNames` (`schedulers/triggerable.py`):
`trigger-build-<machine>`, `trigger-deploy-<machine>`,
`trigger-eval-failed`, and `trigger-eval` for the evaluation of §9.6.
`trigger()` schedules on every builder of the scheduler that it is
called on, so one builder for each scheduler is the only shape that
cannot schedule something that the caller did not ask for. §4.5.7
applies the same rule to the force schedulers for the same reason.

The name `trigger-build-<machine>` is composed in the constants module
of the codebase, by `scheduler_trigger_build_name`, and the evaluation
step gets the **prefix** of that name
(`SCHEDULER_TRIGGER_BUILD_PREFIX`), not the name. The step does not
depend on a codebase, and buildbot keeps every scheduler in one flat
namespace, so a name written into the step would be the name of this
clan inside a module that a second codebase uses (§13.10).

The three other names for a machine, `build-<machine>`,
`deploy-<machine>` and `trigger-deploy-<machine>`, are composed in that
module too, one function each (`builder_build_name`,
`builder_deploy_name`, `scheduler_trigger_deploy_name`). They tie the
builders, the schedulers and the authorisation rules together, so
`builders.py`, `schedulers/`, `authz.py` and `factories/` all read the
one definition. A key that is composed in two modules can differ in one
of them, and only one of the three ways in which it can differ is found
when the configuration is built. `loadFromDict` refuses a scheduler
whose `builderNames` names no builder, with "Unknown builder"
(`buildbot/config/master.py:936-937`). It says nothing about a `Trigger`
step that names a scheduler that does not exist, which is a `ValueError`
raised inside the build that would have deployed the machine
(`buildbot/steps/trigger.py:159`). It says nothing about an endpoint
rule that names a builder that does not exist, which is a grant that
never applies, because the matcher compares the name of the rule with
the name of the builder of the request and no name matches
(`endpointmatchers.py:135-138`).

## 9.4 The evaluation step, and how a record becomes a build

The evaluation step `EvalJobs` (`steps/nix/eval.py`, step name
`nix-eval-jobs`) runs one command on the build host, turns each record
that the command prints into the pipeline of a machine when the record
arrives, and ends when the evaluation ends. The sign step reaches the
signer the same way, as a command on the build host.

Invariants: L-1, L-9, L-11, I-17 (§18).

### The step runs a command; it does not open a socket

A `BuildStep.run()` body executes **in the master process**, whichever
worker the build is assigned to. Only `makeRemoteShellCommand` with
`runCommand` reaches the worker. The socket of the evaluator is on the
build host, and the master runs on another host, where that path does
not exist. A step that made a socket client inside `run()` would get
`ENOENT` from `connect`, and the evaluation builder would never produce
a build. The key that reaches the signer is on the build host too, for
the same reason as the root registration key of the receivers (§12.3).

Both steps are therefore shell steps that run on the worker:

| Step | Command |
|---|---|
| `EvalJobs` | `clan-destiny-eval-jobs --socket <path> --ref <ref> --timeout <seconds> --machine <machine> …` |
| `Sign` | `ssh <the options of §12.8> -i <signer caller key> clan-signer@<signer host>`, with the request of §7.4 as its standard input |

Each step of the build host is a `SleepLockedShellMixin` step
(`steps/utils.py`): its command runs under `systemd-inhibit --what=sleep`,
so the build host does not suspend while the command runs (§6).

`Sign` has the shape that the receiver steps use (§12.7): one JSON line
in, one JSON line out, and the forced command on the far end decides
everything. The step reads the answer and not only the exit status. A
`failure` is a refusal, and fails the step with the words of the signer
in a `refusal` log. An answer that cannot be decoded is a session that
did not reach the signer. A `sign-done` with a non-zero status is not
believed, because the copy after it trusts the property that the step
sets. On success, the step sets `nix_signed_by` to the list of the key
names of the answer.

`Sign` skips, with a `policy` log, a machine that the signing policy of
the reference does not cover. It reads that from the policy table of the
master (`factories/machine.py`, `covers`), which is not a security
check: the signer checks its own copy of the table (§7.4).

`Sign` has an explicit deadline of 1200 seconds, as both its silence
`timeout` and its `maxTime` (`SIGN_DEADLINE_SEC`, in
`factories/machine.py`): the signer prints nothing until it answers, so
the silence timeout has to be as long as the whole. It is longer than
everything that the signer can spend on one request: its reference
resolution, its record read, its signature and two ssh connects.
`clan-signer.nix` asserts that these stay below it (§7.6), so the
refusal of the signer arrives before buildbot closes the session.

**Not TCP, and not an ssh forward to the evaluator.** Each of them would
also let the master reach the evaluator. Both would replace a uid and
group check on a unix socket with nothing, and would put an
unauthenticated request parser in front of the most network-exposed host
of the topology. A command on the worker costs one process for each run
and keeps the peer check. The signer is reached over ssh because it is
on another host, and what admits the caller there is a key whose forced
command is the signer (§7.6): the authentication that the socket of the
evaluator gets from its group, the signer gets from sshd.

### Reading the stream as it arrives

`clan-destiny-eval-jobs` writes one JSON line for each response to
standard output. The step attaches a `LineConsumerLogObserver` to its
`stdio` log and parses each line when it is delivered. Only whole lines
reach an observer, so a record is never parsed in halves. Two limits
apply to a line on the way. The worker splits each line of 4096
characters or more into pieces before the master sees it:
`BotBase.__init__` sets `max_line_length = 4096`
(`buildbot_worker/base.py:238`), and `LineBoundaryFinder.append` splits
at it (`buildbot_worker/util/lineboundaries.py`). That is the bound that
the protocol sizes a message against (`wire.MAX_LINE_BYTES`, §8.7). The
observer has a limit of its own, above which it **drops a line with no
message**. The step raises it to the response bound of the protocol
(`wire.MAX_RESPONSE_BYTES`), so that it never drops a line that the
worker let through. A dropped record would be a machine that is never
built, with no error.

The observer runs on the reactor thread, which is where
`scheduler.trigger()` must be called from. The call returns as soon as
the trigger is scheduled. A line that the step cannot decode does not
raise in the observer: the step keeps it, and fails after the command
ends.

The step triggers a machine as soon as the record of that machine
arrives, and does not wait for the last one. On a cold fleet the records
are minutes apart, and a machine whose derivation path is known has no
reason to wait. §9.2 gives the precondition that makes this correct and
where it is asserted.

The source stamp of each triggered build carries the reference that this
build evaluated, as its branch, and the commit that the evaluator
resolved, as its revision. The branch is the full reference name,
unchanged: `Build.setupBuildProperties` copies it into the `branch`
property of the pipeline (`buildbot/process/build.py:311`), and that
property selects the signing policy (§14.3). A prefix added or removed
on the way would select a policy for a name that nobody pushed. The
revision is the resolution and not the revision of the change, because a
newer change can replace the reference between the arrival of the change
and the evaluation.

With the source stamp, a trigger gives the pipeline what it builds and
decides on, as properties: `clan_machine`, the derivation path
(`nix_drv_path`), the output path (`nix_out_path`), the commit
(`nix_commit`), the vars verdict of the machine as `clan_gate_ok`,
`clan_gate_report` and `clan_gate_error`, and the running generation of
the master as `master_evaluating_generation` (§9.6). The step sets
`nix_commit`, `nix_source_path` and `master_evaluating_generation` on
the evaluation build itself. It reads the generation when it starts,
before the command, from `settings.running_generation()`.

The step has three deadlines from one budget, which Nix computes from
the worst case of the evaluator (§8.3), so the first to expire is always
the one that can say why. The evaluator refuses with a reason. Then
`--timeout` ends the command a minute later with a message of its own
(`services.evaluatorClientTimeoutSec`). Then the `maxTime` of the step,
a minute after that (`services.evaluatorStepMaxTimeSec`), ends a command
that hangs, and with it the step and its lock. The settings model
refuses a `maxTime` that is not longer than the client deadline. The
step sets no silence `timeout`: the command prints nothing until the
first record, and a cold fetch of the flake inputs followed by the
evaluation of the first machine can be silent for longer than the twenty
minutes of buildbot, which would end a healthy evaluation before its
budget.

**`Triggerable.trigger` returns two deferreds.** The first fires with
`(bsid, brids)` when the buildset exists, and it is the one that fails
when the buildset cannot be created. The second fires with
`(results, brids)` when the buildset completes, and is registered only
after the first succeeded (`buildbot/schedulers/triggerable.py`,
`trigger` and `setup_waiter`), so after a failure to create it never
fires. The step collects the first deferred of every trigger and waits
for all of them before it returns: a buildset that could not be created
fails the step and is named in its `unscheduled` log. Without that, the
machine would only be absent from the run. The second deferred is not
read, and carries an errback that does nothing, because it fails only
when its scheduler stops before the build completes, which is for that
build to report.

The evaluation reports on every machine that it was asked about. A
record names a machine, and the `--select` expression makes the
attribute of an error the name of that machine too, an absence included
(§8.9). When `evaluate-done` says that the list is complete, a machine
that is in neither the records nor the errors was dropped by the
evaluation. The step refuses such a run, and names the machines in an
`unanswered` log. The check is the mirror of the one that refuses a
record for a machine that this master does not build: without both, a
machine that was dropped and a machine that nobody asked about give the
same result, which is no build, no error, and a green run. A machine
that is reported twice is refused too, because two records for one
machine are not the list of one evaluation.

The step fails when one of these is true, in this order: a buildset
could not be created; a line could not be read, or named a machine with
no pipeline, or named a machine twice; the evaluator sent a fatal error;
the command failed; the stream ended without `evaluate-done`; a
requested machine has no answer.

The verdict of the evaluation is WARNINGS, and never FAILURE, for four
findings that leave the run sound: an attribute that failed to evaluate
(it has its own failed build on the `eval-failed` builder, and a line in
the `eval-errors` log), the shared generators that machines define
differently, which `evaluate-done` lists when the run is complete
(§11.3, §11.5) and the step writes to a `vars` log, and the two findings
of the next heading. None holds back a trigger: by then, every machine
has its own verdict, which already names the generator that it disagrees
on.

### A machine list older than the commit

The step asks for the machines of the table that the master read when it
started. The master reads a new table only after the deployment of its
host drains it and starts it again (§4.1.1). The commit of a push can
therefore have another machine list than the one that the step asks
with, in two ways, and the step reports each.

| Finding | Source | Log | What the step does |
|---|---|---|---|
| a machine asked for that the commit does not have | a `job-error` with `absent` (§8.9) | `absent` | no build on the `eval-failed` builder; the machine counts as answered |
| a machine of the commit that this master does not know | `unrequested_machines` of `evaluate-done` (§8.7), without the names of `known_machines` | `unknown` | nothing: the machine was not evaluated and has no build |

`known_machines` is every row of the ownership table, built or not
(`tables.Ownership.names`), so a machine that the clan does not build is
not reported as unknown. The names of `unrequested_machines` are text
from the commit, and the step only writes them to the log.

The step cannot build an unknown machine. A pipeline needs a builder and
a scheduler, and both are fixed when the master starts (§9.3). The
machine was also not in the request, so there is no record of it. The
report replaces a run that is green while a machine of the commit has no
build at all.

Each log ends with the cause, what occurs with no action, and the
correction when it does not occur (`_OLD_MACHINE_LIST`): "The machine
list of this master is older than the commit. When a pipeline deploys
the host of the master from this commit or a newer one, the master
starts again by itself and evaluates this reference again. If no
pipeline deploys that host, for example because the signing policy of
this reference does not cover it or its pipeline stopped, deploy the
host of the master from this commit or a newer one." In the first case,
the deployment drains the master and starts it again, and the master
evaluates the run again with the new table (§9.6). The warning is then
on the first evaluation only. In the second case, a deployment of the
master host is the correction, and the restart and the new evaluation
follow from it (§20.4). Until then, every push gives the same warning.

An absence is a warning and not a failed build because nothing in the
commit is wrong. A failed build on the `eval-failed` builder for it
would read as an evaluation error of a machine, would occur again on
every push until the master runs the new table, and would not say what
to do.

The two ends can run different revisions. An evaluator older than the
step sends neither `absent` nor `unrequested_machines`, and both have
safe defaults (§13.6): the absence is then an evaluation error with its
failed build, and no machine is reported as unknown. A step older than
the evaluator ignores the two fields, with the same result.

A run in which no machine evaluates carries no machine names (§8.3) and
reports no unknown machine. That run is already red.

### The evaluation build ends with the evaluation

Nothing in the evaluation build waits for the machines. Each pipeline is
triggered with `waited_for=False`, is a build of its own that is linked
to the evaluation as its parent ("Triggered from"), and reports on its
own row. The result of the evaluation build is the verdict of the
evaluation.

A wait would cost more than a row. A builder runs one build for each
worker at a time (`buildbot/process/workerforbuilder.py`,
`isAvailable`), and the evaluation builder has one worker. A step that
waited would keep the only evaluation slot of the build host for the
length of a fleet build, and the next push, on any branch, would queue
behind it. The lock of §8.10 (the master lock `nix-eval`,
`factories/eval.py`, `eval_lock`) is held by the evaluation step and so
is released with it.

Without a waiting step, three things follow. There is no deadline on the
children, because nothing is held open. A stop of an evaluation build
stops the evaluation command, and the pipelines that it already
triggered continue, each with a stop of its own. An EXCEPTION of a child
is that child's, and does not make the evaluation build an EXCEPTION,
which would put the build host in quarantine a second time (§5.1).

`waited_for=False` also decides what a quick shutdown of the master does
to a pipeline in progress: it is retried after the restart, where a
waited-for child would be cancelled (`buildbot/process/botmaster.py:166`).

### Dynamic steps, for the record

Steps can be added to a running build with
`build.addStepsAfterCurrentStep` (`buildbot/process/build.py:669`), and
nothing here does.

A step that must vary for each build varies through a renderable. At
configuration time a step is a template: `BuildStep.__new__` stores a
`_BuildStepFactory` and wraps the class so that an attribute assignment
after `__init__` raises (`buildbot/process/buildstep.py:160-170`,
`:331`). The instance of a build is a different object:
`_BuildStepFactory.buildStep` creates it with
`object.__new__(self.step_class)`, which bypasses that wrapper
(`:120-125`), so a step can set its own `descriptionDone` from `run`, as
the shipped steps do (`buildbot/steps/worker.py:107-159`). A change to a
step at configuration time is the thing that does nothing, with no
error.

The evaluation step calls `Triggerable.trigger()` directly and does not
subclass `Trigger`. `Trigger` schedules its whole set at once and then
waits, while this step must schedule one job at a time as the records
arrive. buildbot-nix calls `trigger()` directly for the same reason
(`build_trigger.py:57`, `:255-263`).

## 9.5 A failure stops the pipeline

A buildbot step does not stop its build when it fails. `haltOnFailure`
defaults to false and `flunkOnFailure` to true
(`buildbot/process/results.py:94-98`, buildbot v4.4.0a1), so the default
is a build that goes red and continues. Only `haltOnFailure` sets the
terminate flag that `Build.getNextStep` reads
(`buildbot/process/results.py:58-64`, `buildbot/process/build.py:684`).
`ShellCommand` does not set it either: of the shipped steps, only
`Configure`, `Compile` and the `worker.*` steps do.

**Every step of the pipeline of a machine that makes what the next step
uses therefore sets it**: the build, the signature, the copy, the
signature repair, the root registration, and the vars verdict when the
gate did not run (§11.6). Without it, a failed build is followed by a
signer that is asked for a closure that its store does not hold, a
failed copy by a receiver that is told to pin a closure that it never
received, and a failed root registration by a deployment of a closure
that has no root in the zone cache. Each is a second red row for one
problem, and the last is a deployment that cannot work. `EXCEPTION`,
`RETRY` and `CANCELLED` already terminate a build with no flag, so this
makes `FAILURE` behave as those three do and adds no new control flow.

`SKIPPED` never terminates, whichever way it is produced: a false
`doStepIf` (`buildbot/process/buildstep.py:572`) or a step that returns
it from `run`. The rule above depends on that: the sign step skips a
machine that its policy does not cover, and the input recovery of the
deployment skips on every build that was not forced. Both are the usual
path, and a `SKIPPED` that terminated would stop most runs partway.

Two steps run in each case, by `alwaysRun`, because neither depends on
an earlier step. The out-links are removed (`rm -rf -- out-links`): they
root every closure that this builder makes until they are removed, and a
failed build that kept them would use disk space that nothing reclaims.
A removal that fails gives WARNINGS, because a link that stays only uses
disk space. The vars verdict is reported: it is a function of the
evaluated tree and not of the closure, so it is useful also on a build
that failed before it.

## 9.6 The run that changes the master is evaluated again

Invariants: L-15, L-16 (§18).

A run is evaluated with the settings and the tables of the running
master. When the same run deploys a new settings file to the master
host, the master drains and starts again on it (§4.1.1). The master then
evaluates that reference again, one time, with the new settings and
tables. A push whose commit changes the machine list is thus evaluated
with the machine list of its own commit (§9.4).

**The generation.** The generation of a master is the path of its
settings file, the value of `CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS`
(`settings.SETTINGS_PATH_VARIABLE`). The settings file, the settings
file of the codebase and the two tables are store paths that name each
other (§9.3), so a change of a table, of a policy or of a setting
changes the generation. A change of the package alone does not: the
master drains and starts again (§4.1.1), and evaluates nothing again.

| Generation | Where it is read |
|---|---|
| running | `settings.running_generation()`, from the environment of the process. The first call that succeeds keeps the value for the life of the process, also after a `SIGHUP` |
| installed | `settings.read_installed_generation()`, at each call, from the file that `host.installedGenerationPath` names (§4.1.1, §4.6). Whitespace around the path is ignored |
| evaluating | the property `master_evaluating_generation`: the running generation of the master when the evaluation of the run started |

**The property travels with the run.** `EvalJobs` sets
`master_evaluating_generation` on the evaluation build and on each
pipeline that it triggers (§9.4). The deploy trigger of the pipeline
gives it to the deployment (§9.3). A forced deployment takes it from the
pipeline build that it deploys, with the closure (§12.6). A forced and a
triggered deployment thus follow one rule.

**The deployment of the machine of the master compares the two.** The
deployment builder of `host.machine` has one more step after the
activation, `Reevaluate`, step name `master-reevaluate` (§12.12). The
step reads the installed generation, and compares it with the
evaluating generation of its build:

| Case | Result |
|---|---|
| the build has no evaluating generation | SKIPPED, "the run has no generation"; nothing is triggered |
| the two are equal | SUCCESS, "generation current"; nothing is triggered |
| the two differ | SUCCESS. The step triggers one evaluation of the `branch` of the build on `trigger-eval`, and does not wait for it. The request has the evaluating generation of the build as `master_hold`. A `generation` log names the two generations |
| the file cannot be read, or does not contain an absolute path | FAILURE, with a `generation` log that names the file and `host.installedGenerationPath` |
| the buildset cannot be created | FAILURE, with a `generation` log that names the reference and tells the operator to force its evaluation |

The source stamp of the request has the branch and no revision. The
evaluator resolves the reference itself (§8.5), so the evaluation reads
the head of the reference when it starts, and not the commit of the run.

**The hold.** `builders.hold.can_start_build` is the `canStartBuild` of
the evaluation builder. It refuses a request whose `master_hold` is equal
to the running generation. buildbot calls it as
`canStartBuild(builder, workerforbuilder, buildrequest)`
(`buildbot/process/builder.py:401-402`), and a `BuildRequest` has the
properties of its buildset (`buildbot/process/buildrequest.py:300-327`).
The chooser removes a refused request from
the pass and tries the next request
(`buildbot/process/buildrequestdistributor.py:244-266`), so a held
request does not stop the requests after it. The chooser calls the
function before the worker is substantiated, so a held request does not
wake the build host. A request with no `master_hold` is never held.

The installed generation reaches a running master on one of two paths:

- **The drain.** The deployment runs on the master that evaluated the
  run. The step triggers during the drain. The drain does not start the
  request (§4.1.1), and the hold refuses it in any case, because its
  `master_hold` is the running generation. The master exits when the
  last build ends, and the master that systemd starts runs the installed
  generation. A pending request is a database row with no claim, so it
  stays through the restart. The new master examines each builder when
  it starts (`buildbot/process/botmaster.py:359`), the hold differs from
  its running generation, and the evaluation starts.
- **The hard stop.** A switch that restarts PostgreSQL stops the master
  during the deployment, and the deployment ends in RETRY (§4.1.1). The
  master that the switch starts runs the installed generation, and runs
  the deployment again. The build has the properties of its buildset, so
  it has the evaluating generation of the first run. The activation of
  the same closure succeeds again, and the step triggers. The hold
  differs from the running generation, so the evaluation starts at once.

**No loop.** The evaluation that the step triggers has the installed
generation as its evaluating generation, because that is the running
generation of the master that runs it. Its own deployment of the machine
of the master therefore finds the two generations equal, and triggers
nothing.

**The collapse.** When buildbot adds a request, it collapses the older
pending requests of the builder into the new one, and completes each
collapsed request as SKIPPED (`BuildRequestCollapser.collapse`,
`buildbot/process/buildrequest.py:81-117`). Its default rule,
`BuildRequest.canBeCollapsed` (`:351-447`), compares only the buildset
properties whose source is `Scheduler` (`:342-347`). It does not see
`master_hold`, which a step sets. `builders.hold.collapse_requests` is
the `collapseRequests` of the evaluation builder. It reads the hold
state of the two requests, and returns false when one of the two is held
and the other is not. When the two are held, or neither is, it gives the
answer of the default rule. A held request thus does not swallow a push
that is pending, and a push does not swallow a held request. Two held
requests can collapse into one.

buildbot decides a collapse only when it adds a request. After a drain,
the held evaluation and an evaluation that a push added during the drain
are both pending, and both run (§16.37).
