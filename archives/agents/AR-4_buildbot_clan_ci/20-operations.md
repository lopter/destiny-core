<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 20. Operations

This section decides what the administrator does by hand: when the
pipeline cannot deploy, when a protocol changes, when an owner is
onboarded, the recurring procedures, and the recoveries. One-time setup
commands are in §15.10.

Every procedure says when it applies, what to run, and how to tell it
worked. Commands run from the administrator's checkout of clan-destiny,
at the commit to deliver, unless a host is named. `clan machines update`
deploys as the administrator, over the administrator's own access, and
needs neither the signer nor the master.

The command lines name the hosts by role:

| Placeholder | Host |
|---|---|
| `<master host>` | the machine that runs the buildbot master, its database, the web interface and gitolite |
| `<signer host>` | the machine that runs the signer |
| `<build host>` | the machine that evaluates and builds, `buildHost` in `library/nix/ci/ownership.nix` |
| `<receiver>` | a zone cache host, a value of `zoneReceivers` in `library/nix/ci/ownership.nix` |
| `<machine>` | any machine of the clan |

A placeholder in a `clan machines update` command is the machine name. A
placeholder in an `ssh` command or a store URL is the name that ssh
connects to, the `endPoint` of the machine in the host key table.

## 20.1 Break-glass: deploy by hand when the pipeline cannot

**When.** The pipeline cannot repair a host it depends on (§16.27): the
build host does not attach, every signature is refused, copies are
refused, or the master does not start.

1. Pause the pipeline. In the web interface, disable the push scheduler
   and the force schedulers (administrators only, §4.5.1), then cancel
   every running and pending `build-*` and `deploy-*` build. Disabling
   the schedulers does not stop builds already triggered, and a deploy
   triggered from one of them must not run while `clan machines update`
   switches the same host: the two set the system profile independently,
   and `switch-to-configuration`'s own lock covers only the switch.
2. Deploy the hosts the pipeline runs on, in this order, as one command
   when two of them depend on each other. A host that has two of these
   roles is deployed at the earlier place:

   | Order | Host | Why this place |
   |---|---|---|
   | 1 | the signer's host | every signature passes through it (§16.25) |
   | 2 | the build host | evaluation, builds and the record store (§3.1); deploy it with the signer's host when signing is what broke |
   | 3 | the master's host | the master |
   | 4 | the receivers | the zone caches |
   | 5 | the remaining machines | only those the pipeline cannot reach afterwards |

       clan machines update <signer host> <build host>
       clan machines update <master host>
       clan machines update <receiver>...

3. Wait until the master runs the new unit (§20.4, "Is a restart
   pending?"). The switch of the master's host reloads the master, and
   the drain is short because step 1 cancelled the builds. A master that
   was not running is started by the switch. A deployment by hand starts
   no `deploy-*` build, so the master evaluates nothing again (§9.6).
4. Push the commit that was deployed by hand to `wip`, then enable the
   schedulers again. Until `wip` names the fixing commit, a retried or
   forced run of the broken one can sign it, now that the signer works
   again, and deploy it over what was installed by hand: the superseded
   check of §12.6 sees pipeline builds, not `clan machines update`.

**What the next push does.** It evaluates, builds and signs as usual.
The hosts deployed by hand already run the closures it produces, so
their deployments activate the same closure again, which changes
nothing.

**Worked when:**

| Host | Check |
|---|---|
| the signer's host | `sudo -u clan-signer clan-destiny-signer check` prints `policy <name>: usable` for every policy and exits 0; the command on that host's PATH pins the rendered table (§15.10) |
| the build host | `systemctl is-active buildbot-worker.service clan-evaluator.socket`, and a forced evaluation attaches the worker |
| a receiver | `systemctl is-active nix-grpc-daemon.socket harmonia-dev.socket`; both services are socket-activated (§6.3, §10.4) |
| the master's host | the web interface answers, and the three paths of §20.4 are equal |

## 20.2 Deliver a commit that changes a protocol

**When.** A commit changes a message between the master and the
evaluator, the signer or the deploy agent in a way the other end cannot
read: it removes a field, makes one required, changes what one means, or
adds a field to a request (§16.32; invariant K-6 of §18). Adding a field
to a reply needs none of this.

1. Pause the schedulers (§20.1, step 1).
2. If the change adds a field to a request the deploy agent reads, or an
   operation, every target that is asked for it needs the new agent
   before the master sends it, because an older agent refuses an unknown
   request field and an unknown operation. `add-signatures` is such an
   operation, and its targets are the receivers (§12.11). Deliver the
   commit to every deployable machine first, with
   `clan machines update`, and confirm with `check-agents` (§20.7,
   step 4) that every machine answers. Skip this step for a change to
   the evaluator's or the signer's messages, or to a reply only.
3. Deliver the commit to the three hosts whose services speak to the
   master, in one command:

       clan machines update <build host> <signer host> <master host>

4. Wait until the master runs the new unit (§20.4, "Is a restart
   pending?"), so that it runs the same version as its peers. The switch
   of the master's host reloads the master, and the drain is short
   because step 1 paused the schedulers.
5. Push, then enable the schedulers. The pipeline builds closures those
   hosts already run.

**Worked when** a forced evaluation of `wip` triggers its machines and
signs them, and a forced deployment of one machine reaches its agent.

## 20.3 Onboard a machine owner

**When.** A person is to own a machine and push their own branch.

1. **Revisit the evaluator first.** Granting push access ends the
   **single pusher** condition (§1.1), on which invariant I-12 of §18
   rests. §16.6 accepts an evaluation escape only while it holds, so the
   per-run evaluator sandbox is either built, or accepted again on the
   record in §16.6 with the new pusher named, before anything below.
   Every other entry of §16 that cites **single pusher** is revisited at
   the same time.
2. Give the person an account in the identity tables that destiny-config
   provides (`config.lib.clan-destiny.usergroups`), and make the login a
   member of the `buildbot-login` group, so that the web interface
   accepts it (§4.4). The login needs an account on the master's host:
   the master's module asserts it.
3. Give the machine an owner in its ownership row, the `owner` setting
   of the machine in the `ownership` clan service instance (§15.2). That
   creates the owner's signing policy, `user-<owner>`, whose key
   versions default to one `live` version unless `policyKeyVersions` in
   `library/nix/ci/ownership.nix` names it, and whose references are
   `refs/heads/<owner>/…`. Run `clan vars generate`, which creates the
   policy's keypair, the generator
   `clan-destiny-signing-policy-user-<owner>-1`. Adding a policy leaves
   every deployable machine's evaluation failing until the var is
   committed (§16.23), so commit it in the same change.
4. Deliver it as a vars change. The new public half joins the integrity
   set of every deployable machine, the receivers included (§16.31), and
   the private half goes to the signer's host, so
   `clan machines update` every deployable machine, the signer's host
   included, then push (§1).
5. Wait until the master runs the new unit (§20.4, "Is a restart
   pending?"). The switch of the master's host in step 4 reloads the
   master, which drains and starts again. Its tables give the owner the
   force schedulers of their machine and the signing policy of their
   branch only after that start.
6. Add the owner's stanza to `gitolite-admin` (§14.2) and push it.
7. Run check 64 of §17 as the owner, and `check-agents` (§20.7, step 4)
   for the owner's machine.

**Worked when** check 64 passes, and a push to `refs/heads/<owner>/x`
signs the owner's machine and no other.

## 20.4 Follow a restart of the master, and restart it by hand

**When.** A deployment of the master's host changed
`buildbot-master.service`, and the master is to be followed through its
drain and its start (§4.1.1, §9.6). Or a change that the unit does not
see needs a restart by hand: the rotation of a credential that the
master reads at its start (§19, §20.6, §20.13). Or the master did not
start again.

A deployment that changes the unit reloads it, and the master drains
and starts again by itself (§4.1.1). The output of the switch names the
unit under "reloading the following units". A reconfiguration
(`SIGHUP`) re-reads only the configuration file that the process
started with, and applies no new package or settings file.

The evaluation step says when the master runs an older machine list
than a commit: it gives WARNINGS with an `absent` log for a machine that
the commit removed, and with an `unknown` log for a machine that the
commit added (§9.4). Both logs end with the text of §9.4, which starts
with "The machine list of this master is older than the commit". When
the run deploys the master's host, the evaluation that the master runs
again after its start gives neither (§9.6). When no run deploys that
host, deploy it from the commit or a newer one, as the text says. The `unknown` log does not name the installer images
`nixos-installer-<variant>`, because the pattern of the evaluator
excludes them (§8.7). A configuration of the flake that is in no
ownership table and that the pattern does not match is named on every
push: that name is not a sign of an older machine list.

**Is a drain in progress?** On the master's host:

    journalctl -u buildbot-master -g 'Initiating clean shutdown|Waiting for|BuildMaster is running'

A drain is in progress when "Initiating clean shutdown" has no
"BuildMaster is running" after it. "Waiting for <n> build(s) to finish"
gives the number of builds that the drain waits for. The web interface
shows them, and the requests that do not start until the master runs
again.

**Is an evaluation held?** The deployment of the machine of the master
has a `master-reevaluate` step with "evaluation of <reference>
requested", and a `generation` log that names the evaluating generation
and the installed generation. The `eval` builder then has a pending
request that does not start while the master runs the evaluating
generation. A held request on a master that is not draining waits until
the next start of the master; a restart by hand, below, starts it.

**Is a restart pending?** On the master's host, compare the settings
path that the running process holds with the one that the unit names,
and with the installed generation:

    tr '\0' '\n' </proc/$(systemctl show -p MainPID --value buildbot-master)/environ \
      | grep CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS
    systemctl show -p Environment --value buildbot-master \
      | tr ' ' '\n' | grep CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS
    cat /etc/clan-destiny/buildbot-master/installed-generation

Different paths mean that the master runs an older generation: a drain
is in progress, or the master did not start again. A changed package
with equal paths means the same; `systemctl status buildbot-master`
shows both the unit's command line and the process's.

**Restart by hand.** Ask for the same drain as a deployment does:

    systemctl reload buildbot-master

The running builds complete, the master exits, and systemd starts it
again 5 seconds later (§4.1.1). A plain `systemctl restart` does not
wait: it ends every running build in RETRY, and buildbot runs each again
after the start, so duplicated pipelines and a refused concurrent
deployment are the cost, not a wrong result. The unit's `preStart`
applies any database migration.

**Keep the master down.** `systemctl stop buildbot-master`. systemd does
not start again a unit that a stop job stopped. A stop during a drain
ends the running builds in RETRY: the quick shutdown of the stop returns
at once, because a drain runs (`buildbot/master.py:386-387`,
`buildbot/process/botmaster.py:142-143`), and the master marks each
build that is not complete as RETRY when it stops
(`buildbot/data/masters.py:149-175`). `systemctl start buildbot-master`
starts it again.

**The master did not start again.** The web interface does not answer,
and nothing else reports it (§16.27). systemd stops after 5 starts in
300 seconds, and the unit stays failed. Read the cause in
`journalctl -u buildbot-master`. When the cause is in the configuration,
deploy a correction of the master's host by hand (§20.1): the switch
resets the failed units (nixpkgs,
`pkgs/by-name/sw/switch-to-configuration-ng/src/main.rs:2353-2356`) and
starts each active target again (`:1247-1268`), which starts the master
(§4.1.1). Otherwise, correct the cause on the host, then:

    systemctl reset-failed buildbot-master
    systemctl start buildbot-master

A push made while the master is down reaches it if the master is back
before the git hook's retries are spent, 45 seconds or less with the
defaults of `library/nix/nixosModules/ci/gitolite-hook.nix` (§14.1). The
master records the pushes during a drain, and is down between its exit
and its next start. A push lost while it is down is recovered with
§20.9.

**Worked when** `journalctl -u buildbot-master` shows "BuildMaster is
running" after the last "Initiating clean shutdown", the web interface
answers, both workers are listed (the latent one attached once a build
wakes it), the three paths above are equal, and the `eval` builder has
no pending request that does not start.

## 20.5 Recover a switch that did not finish

**When.** A deployment row is red at its activation step, or a machine
reports a mix of old and new units.

The switch runs as the transient unit `clan-destiny-deploy-<machine>` on
the target, detached from the ssh session (§12.5, L-7 of §18). On the
target:

    systemctl status clan-destiny-deploy-<machine>
    journalctl -u clan-destiny-deploy-<machine> -n 200
    readlink /nix/var/nix/profiles/system /run/current-system

| State | Action |
|---|---|
| the unit is still active | wait for it: it runs to completion whatever happened to the session. A deployment that arrives meanwhile waits up to the agent's `lockWaitSec`, 600 seconds, reports the wait every 30 seconds, and is then refused (§12.5) |
| the unit failed, and the profile names the new closure | the boot entry for it exists, because `boot` runs before `switch`. The agent does not roll back. Fix the cause the journal names, then force `deploy-<machine>` again: setting the profile and both `switch-to-configuration` calls are idempotent on one closure. By hand, as root: `/nix/var/nix/profiles/system/bin/switch-to-configuration switch` |
| the new closure is wrong | `nix-env -p /nix/var/nix/profiles/system --rollback`, then `/nix/var/nix/profiles/system/bin/switch-to-configuration switch`; or reboot and pick the previous generation in the boot menu |

**Worked when** `/run/current-system` and the profile name the same
closure, and `systemctl --failed` lists nothing new.

## 20.6 Rotate an ssh keypair between the CI hosts

**When.** A private half may have leaked, or on schedule. A key change is
a vars change, so the administrator delivers it before it reaches `wip`
(§1, §16.27). §19 lists every credential; these are the ones that join
the CI hosts (the names are in `library/nix/ci/generators.nix`):

| Generator | Private half | Public half |
|---|---|---|
| `clan-destiny-deploy-activate-key` | the master's host | every deployable machine |
| `clan-destiny-deploy-register-root-key` | the build host | every receiver |
| `clan-destiny-signer-sign-request-key` | the build host | the signer's host |
| `clan-destiny-signer-build-host-key` | the signer's host | the build host |
| `clan-destiny-ci-git-key` | the build host, the signer's host | `gitolite-admin` |

1. Regenerate, on a branch nobody pushes yet. The generator is shared, so
   naming any one holder regenerates the value for all of them:

       clan vars generate <a holder> --generator <generator> --regenerate

2. For `clan-destiny-ci-git-key` only: add the new public half to
   `gitolite-admin` beside the old one, and push `gitolite-admin`.
3. Deliver. For the two deploy keys, the pipeline cannot do it, because
   the private holder would hold a key no target accepts yet (§12.8):
   pause the schedulers (§20.1, step 1), `clan machines update` every
   holder of the public half first, and the private holder last. For the
   other keys, deliver to every holder in one command:
   `clan machines update <every host in both columns>`.
4. Commit the vars and push to `wip`. The pipeline then builds closures
   the holders already run.
5. For `clan-destiny-ci-git-key`: remove the old public half from
   `gitolite-admin`.

An offline machine keeps the old public half of the deploy key, and the
pipeline's probe reports it as a FAILURE, "refused", rather than as
offline (§12.6). Run `clan machines update <machine>` when it is back.

The worker password (`clan-destiny-buildbot-worker-<build host>`) and
the change-source password (`clan-destiny-buildbot-change-source`)
follow the same order: regenerate, `clan machines update` their holders
(the master's host and the build host for the first, the master's host
for the second, which runs both the master and the git hook), then push,
then restart the master by hand (§20.4), which reads both when it
starts. The path of each password stays the same, so the switch does not
reload the master (§19).

**Worked when** the next push signs, copies, pins and deploys every
reachable machine, and `clan-destiny-signer check` on the signer's host
reports every policy as `usable`.

## 20.7 Rotate a signing policy key

**When.** On schedule, or when a policy's private half may have leaked
and nothing was signed with it; otherwise revoke it (§20.8).

1. Add version `v+1` of the policy to `policyKeyVersions` in
   `library/nix/ci/ownership.nix` as `live` (§15.2), keeping `v` as
   `live`. A policy that is not in `policyKeyVersions` has
   `defaultKeyVersions`, so its first rotation writes both versions.
2. `clan vars generate`, which creates the new version's keypair.
3. Deliver it: the new public half is read by every deployable machine,
   the receivers included (§12.4, §10.1), and the private half by the
   signer's host. `clan machines update` every deployable machine, the
   signer's host included. From then on the signer signs with both
   versions.
4. Confirm that every target accepts `v+1`, and every receiver accepts
   it for the machines of its zone, with the master's `check-agents`
   command (§12.10). It reads the master's deploy key, which only
   `buildbot-master` can read, so on the master's host:

       sudo -u buildbot-master clan-destiny-buildbot-master check-agents

   The command on that host's PATH reads the settings file of the
   master's unit as deployed, which during a drain is newer than the one
   the running master holds (§20.4); that is the table this check should
   read. `--settings <file>` overrides it. It
   prints `<machine>: ok` or `<machine>: <problem>` for each built
   machine. It exits 1 and names each target that did not answer or
   does not accept a live key, each receiver whose zone table lacks one,
   and each agent too old to report its keys.
   `clan machines update` each host it names and run it again; `v` is
   not retired before it exits 0. A machine skipped here accepts no
   closure signed after step 6.
5. Commit and push to `wip`. The pipeline builds closures the machines
   already run.
6. Mark `v` as `retired` and push. No var changes, so the pipeline
   delivers it: the signer stops signing with `v`, and targets keep `v`
   in their integrity set for the closures already signed with it.

An existing version is never regenerated in place: the key name
(`clan-<policy>-<version>`) is part of the signature, and a new keypair
under an old name is refused by every target that holds the old public
half (§7.8).

**Worked when** `check-agents` exits 0 after step 3, and the next push
deploys every reachable machine of the policy.

## 20.8 Revoke a signing policy key

**When.** A private half has leaked, and closures may have been signed
with it.

1. If a person's access is the cause, remove their push access in
   `gitolite-admin` first (§7.10).
2. Mark the version `revoked` in `policyKeyVersions`. If it was the
   policy's only `live` version, add `v+1` as `live` in the same edit,
   and `clan vars generate`.
3. `clan machines update <signer host>` first, which stops signatures
   with the revoked version from the next request on.
4. `clan machines update` every machine that accepted the policy, and
   every receiver. Until a machine has activated this, it still accepts
   closures already signed with the revoked key (§16.10).
5. Commit and push.
6. Purge, on each receiver and then on each target, with the commands
   of §12.10: find the paths that verify only under the revoked key with
   its two `nix store verify --all` runs; unroot them on a receiver, and
   on a target activate a closure that is clean and delete the old
   generations; then `nix-store --delete` the listed paths. A refusal
   from that last command names a root or a referrer the second step
   missed.

**Worked when** `check-agents` (§20.7, step 4) exits 0 and the purge of
§12.10 reports nothing left.

## 20.9 Recover a push the master never received

**When.** A push does not appear in the web interface. The git hook
makes three attempts within about 45 seconds (§14.1, L-12 of §18); if
the master was down for longer, the pusher's terminal shows
`post-receive: giving up; force an evaluation to build this push`.

Once the master is back, force the evaluation of that reference, with
the owner's own force scheduler or the administrator's fleet-wide one
(§14.5). A forced evaluation resolves the reference's current tip, which
is what the lost change would have built. The change itself stays lost,
which affects only the change history, because evaluation is by
reference. Pushing again works as well.

**Worked when** the evaluation row for that branch names the expected
commit.

## 20.10 Start a worker that did not come back after a resume

**When.** The build host is awake, but builds wait for the worker and
end in EXCEPTION after the substantiation deadline of 300 seconds
(§5.1).

The worker unit stops on the way into suspend, and the resume companion
`buildbot-worker-resume` runs `systemctl start --no-block
buildbot-worker.service` on the way out (§5.1). On the build host:

    systemctl status buildbot-worker
    systemctl start buildbot-worker      # if it is inactive

The master turns away a worker's connection while it is not
substantiating it, so "rejected" lines in the master's log for an awake
host are expected and are not this fault (§6.5).

**Worked when** the next build attaches the worker.

## 20.11 Clean the evaluator after a suspected evaluation escape

**When.** An evaluation may have run code outside its process (§16.6).

1. Pause the schedulers and cancel the running builds (§20.1, step 1),
   so that no evaluation is cut off halfway.
2. On the build host, stop the evaluator. Stopping the unit kills every
   process left in its cgroup, a `setsid` survivor included:

       systemctl stop clan-evaluator.service clan-evaluator.socket

3. Remove what the evaluator's account can write (§8.4):

       rm -rf /var/cache/clan-evaluator/*            # git clones, fetcher and evaluation caches
       rm -f  /var/lib/clan-evaluations/*.json       # the record store
       rm -rf /var/lib/clan-evaluator/logs/* /var/lib/clan-evaluator/gcroots/*

4. If a signature may have been made since the escape, treat the keys
   that made it as leaked: revoke them (§20.8), because a falsified
   record yields a genuine `admin` signature (§16.6).
5. Remove the cause before anything evaluates again: delete or rewind the
   reference whose evaluation escaped, and suspend its pusher's grant in
   `gitolite-admin`. While the **single pusher** condition holds (§1.1)
   that pusher is the administrator, so the source is more likely a
   compromised flake input, which is reverted in the lock file of every
   reference that names it. Otherwise the next evaluation of that
   reference escapes again into a clean cache.
6. Start `clan-evaluator.socket` and `clan-evaluator.service` again,
   enable the schedulers, and push or force an evaluation of `wip`. The
   cache is rebuilt cold, about twelve minutes per machine (§3.2).

Builds still in flight have their signatures refused until that
evaluation has recorded them, which is safe: no record, no signature
(§7.5).

**Worked when** the forced evaluation records every machine and the next
signatures are made.

## 20.12 Unlock a login the web interface locked out

**When.** An administrator or user is refused at the web interface after
five failed attempts (§4.4.3, §16.28). The lock lifts by itself after 900
seconds.

The tally is the directory of `clan-destiny.pam.faillock.dir`
(`library/nix/nixosModules/pam.nix`), so `faillock` without `--dir`
reads the wrong one. As root on the master's host:

    faillock --dir /run/clan-destiny-faillock --user <login>           # list the failures
    faillock --dir /run/clan-destiny-faillock --user <login> --reset   # clear them

The password services of one host share this tally, so the listing also
shows the failures on the other services of the host, and the reset
unlocks the login for all of them. The directory is on a tmpfs, so a
reboot also clears it.

**Worked when** the listing is empty and the login succeeds.

## 20.13 End every web session at once

**When.** A session cookie, or a database backup that holds the session
secret, may have reached the wrong hands (§4.4.6, §16.19).

A session cookie is a JWT signed with the `session_secret` that buildbot
keeps in its database (§4.4.6), so removing the secret invalidates every
cookie. On the master's host:

1. Delete the secret, which belongs to the object named `www` of class
   `buildbot.www.service.WWWService`:

       sudo -u buildbot-master psql buildbot-master \
         -c "DELETE FROM object_state WHERE name = 'session_secret';"

2. Restart the master by hand (§20.4). On start it creates a new secret.

Users reload and sign in again through PAM.

**Worked when** a browser that held a session is asked to sign in again.

## 20.14 Move the buildbot overlay to another revision

**When.** A newer buildbot release is to replace the one that the
overlay of destiny-core pins, or nixpkgs ships buildbot 4.4 or later and
the overlay is dropped (§1, §15.13).

The overlay is `third_party/buildbot.nix` in destiny-core, imported by
`third_party/overlays.nix`. It replaces the buildbot of nixpkgs with
`version` (`4.4.0a1`): the master and the worker build from the
repository tarball of the tag `v<version>`, and the web plugins from the
sdists of the GitHub release. `srcHashes` holds the hash of the tarball
and of each sdist. The master carries two patches, and the overlay does
not run the upstream test suite.

1. Change `version` and every hash of `srcHashes`, or remove the overlay
   from `third_party/overlays.nix`. Review the two patches of the
   master: the first is an upstream commit, and is removed when the new
   version includes it; the second,
   `third_party/buildbot_pb_detach_lost_broker.patch`, is a local patch,
   and is removed only when the new version has the same fix. Update the
   buildbot row of §2.1.
2. Build `buildbot-master` in destiny-core. Its build runs the package's
   suite, which includes `MasterConfig.loadFromDict(initialize())`
   (`library/python/buildbot/master/tests/test_config.py`; §4.6, §13).
   Run `nix flake check` in destiny-core, which runs the `mypy` check of
   the packages against the new version (§13) and the
   `buildbot-master-write-config` checks.
3. Check every buildbot `file:line` citation of §4, §5 and §9 against
   the new revision, and the symbols the other citations name. A
   behaviour that moved is a finding before it is a citation fix.
4. Update the destiny-core input of clan-destiny, and build the master's
   host, whose rendered settings run `validate-config` (§4.6).
5. The overlay also builds `buildbot-worker`, so the master's host and
   the build host change together. Pause the schedulers (§20.1, step 1),
   and deliver both in one command. The switch of the master's host
   reloads the master, which drains and starts again on the new version
   (§20.4):

       clan machines update <master host> <build host>

6. Push, then enable the schedulers.

**Back out** when the new master does not start: on the master's host,
activate the previous generation and start the master on it, then
revert the overlay change:

    nix-env -p /nix/var/nix/profiles/system --rollback
    /nix/var/nix/profiles/system/bin/switch-to-configuration switch

The switch resets the failed units (`main.rs:2353-2356`), and starts
each active target again (`:1247-1268`), which starts the master unit of
the previous generation (§4.1.1). When the master was still running, the
switch reloads it, and it drains and starts again on the previous
version. Roll the build host
back the same way if its worker does not attach.

**Worked when** the master starts on the new version, both workers are
listed, and one forced evaluation runs to its deployments.

## 20.15 Deliver a machine's rotated age key

**When.** A machine's sops age key has been rotated. The pipeline
uploads no secret (§12.5), so a machine whose key changed cannot decrypt
the secrets of its next closure.

    clan vars upload <machine>

before the machine's next deployment, by the pipeline or by hand.

**Worked when** the machine's next activation reports no sops
decryption error.

## 20.16 Release the roots of a machine that left a receiver's zone

**When.** A machine was removed from the fleet or moved to another zone.
Its root directory on the old receiver stays, and keeps its closures
rooted, until an administrator removes it (§10.5).

On that receiver, as root (the directory is the agent's `gcRootsDir`):

    rm -r /nix/var/nix/gcroots/clan-destiny/<machine>/

The next collection that has to free space takes the closures.

**Worked when** the directory is gone.

## 20.17 Resume a copy its deadline ended

**When.** A machine's copy step to its zone cache failed on its
`maxTime`, `clan-destiny.ci.buildbot-master.deploy.copyMaxTimeSec`
(eight hours by default), typically the first copy to a distant zone
(§10.1, §16.13).

What the receiver substituted stays valid, so the next run copies only
what is left. Force the evaluation of the reference again, or push.

**Worked when** the copy step of the new run succeeds.

## 20.18 Repair the signatures of a receiver by hand

**When.** A machine's `AddSignatures` step failed with a `repair` log
(§12.11): the request was longer than 4 MiB, or the receiver's forced
command does not allow the operation for the builder's key.

On the build host, as an administrator who can ssh as root to the
receiver and whose account is in the build host's `allowed-users`
(§5.4), run the command of the log:

    clan-destiny buildbot repair-signatures \
      --receiver <receiver> \
      --toplevel <toplevel>

`--policy` names the deploy agent policy that gives the integrity set,
and defaults to `/etc/clan-destiny/deploy-agent.json`, which the agent's
module installs on every host that runs the agent (§12.11). Only a
signature by a key of that set counts, as in the integrity check of
§12.4 step 5: a copy that carries only a signature of another key, a
purged one (§7.10) for example, is unsigned.

The command (`toolbelt.commands.buildbot.repair_signatures` in
destiny-core) does three things, and stops at the first that fails:

1. It lists the input-addressed paths of the closure that have no
   signature by a key of the integrity set on the receiver, from
   `ssh root@<receiver> nix path-info --json-format 1 --json --recursive <toplevel>`,
   which reads the receiver's store on the receiver. Through the zone
   cache, nix asks for each path in turn, and a closure takes minutes
   across zones (§12.11). With no such path, it reports "Nothing to
   repair" and exits 0.
2. It runs
   `nix store copy-sigs --store 'ssh-ng://root@<receiver>?max-connections=16' --substituter daemon --stdin`,
   with the paths of step 1 on standard input, which adds the signatures
   of the build host's copies to the receiver's copies with the same NAR
   hash, NAR size and references (`CmdCopySigs::run`,
   `src/nix/sigs.cc:39-84`). It goes through the administrator's own ssh
   key and root on the receiver, not through the agent, as
   `clan machines update` does. `copy-sigs` runs its paths on a pool of
   `http-connections` threads (`src/nix/sigs.cc:49`), but an `ssh-ng`
   store opens one connection unless `max-connections` says more
   (`src/libstore/include/nix/store/remote-store.hh:28-29`), and each
   path costs two round trips on it.
3. It lists the unsigned paths again, with the same test. When some
   remain, it names them, prints the commands of §20.19 with the
   receiver and the paths filled in, and exits 1.

Then rebuild the build.

**Worked when** the command reports no unsigned path, and `RegisterRoot`
of the rebuilt build succeeds.

## 20.19 Replace a receiver's copy that differs from the build host's

**When.** `AddSignatures` refused a signature because it does not verify
over the receiver's copy, or §20.18 step 3 named a path, and
`RegisterRoot` failed naming that path (§12.11, §16.36). The receiver
built the path itself, and the build is not reproducible.

Replace the receiver's copy with the build host's. On the build host,
as the administrator of §20.18, run the commands that §20.18 step 3
prints:

    nix copy --to "file://$HOME/clan-destiny-repair?compression=zstd" <path>...
    scp -r $HOME/clan-destiny-repair root@<receiver>:
    ssh root@<receiver> "nix store repair \
      --option substituters file:///root/clan-destiny-repair \
      --option max-jobs 0 --option builders '' <path>..."

The first command writes the build host's copies, with their
signatures, to a binary cache in the administrator's home, compressed
with zstd: a binary cache compresses with xz by default (`compression`,
nix `src/libstore/include/nix/store/binary-cache-store.hh:28-35`), which
is slow for a large path, and the narinfo names the compression, so the
reader needs no option. The URL is quoted, because a shell can expand
`?`. The second copies it to root's home on the receiver, so no
credential of the build host reaches the receiver, and no other account
on either host can create the directory first, as it could in `/tmp`.
The third substitutes from that cache only.

`nix store repair` substitutes the path again and replaces the copy
(`Worker::repairPath`, `src/libstore/build/entry-points.cc:143-166`).
When the substitution fails and the path's deriver is valid, which it is
on a receiver that built the path, the same function builds the deriver
again instead, and reports success with a copy that is unsigned again.
`max-jobs 0` with no builder makes that build fail, so a failed
substitution fails the command: a cache without the path gives "cannot
repair path". A path that `nix store repair` cannot substitute has no
integrity signature on the build host either, which means that the
signer did not sign this closure. The substitute carries the build
host's signatures, which the receiver trusts, because they are in its
integrity set. Then run the command of §20.18 again, and rebuild the
build. A target that holds such a copy is repaired the same way, with
its zone cache as the only substituter, once the receiver's copy is
repaired.

**Worked when** `nix path-info --sigs <path>` on the receiver shows a key
of the integrity set, and `RegisterRoot` of the rebuilt build succeeds.
