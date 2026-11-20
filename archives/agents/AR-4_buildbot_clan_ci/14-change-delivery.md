<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 14. Change delivery

This section specifies how a push reaches the master as a change, who can
push to which reference, and how a reference selects a signing policy
and the machines that it can deploy.

In this section, the paths of the master code are relative to the
destiny-core package
`library/python/buildbot/master/clan_destiny/buildbot/master/`.

## 14.1 The gitolite hook

Invariants: L-12 (§18).

A push to any reference of clan-destiny produces a change. gitolite runs
on the master host, and `nixosModules/ci/gitolite-hook.nix` (clan-destiny,
option `clan-destiny.ci.gitolite-hook.enable`) installs a `post-receive`
hook there through `services.gitolite.commonHooks`, so the hook is the
same file in every repository that gitolite serves. It is a shell
wrapper around `clan-destiny-git-changesource` (§13.1; destiny-core,
`library/python/buildbot/changesource/`), and the wrapper owns four
things:

- the gate for each repository: it does nothing unless gitolite exported
  `GL_OPTION_BUILDBOT_NOTIFY=1`, which the gitolite option
  `ENV.BUILDBOT_NOTIFY = 1` produces for a repository;
- the buffer of standard input in a temporary file, so that a retry can
  read the pushed references a second time;
- the retry: `attempts` attempts, three by default, with a wait that
  starts at `retryDelaySec`, 5 seconds by default, and doubles each
  time. With the defaults, the waits are 5 and then 10 seconds, so a
  master that restarts has about 45 seconds to come back. Each attempt
  is bounded as a whole (the connection, the login and the
  acknowledgement of every change) by the `--timeout` of the program,
  `timeoutSec`, ten seconds by default, so a master that accepts the
  connection and then hangs cannot hold the push;
- the change password, which the program reads from the file that
  `--password-file` names. It is never on the command line, where any
  account on the host could read it in the process list, and never in
  the environment, which every child process inherits.

The hook never fails a push: every path of the wrapper exits with 0. A
change that the master did not hear about costs a build, which a later
push or a force button makes up. A hook that failed would make every
push look broken to the person who pushes. `git push` does wait for the
hook, so a push that the master cannot take returns after the retries
run out, about 45 seconds, with the lines of the hook on its standard
error: `post-receive: the orchestrator was not told (attempt N of M)`
for each attempt, then
`post-receive: giving up; force an evaluation to build this push`
(§20.9).

The program connects to the `PBChangeSource` of the master over the PB
listener that the workers use (§5.3), at
`<master.host>:<master.port>`. `master.port` defaults to
`ports.buildbot.master.pbTLS`; destiny-config provides `master.host`,
which must be a name that the certificate of the master carries. The
connection is a Twisted `tls:` endpoint with `trustRoots=` set to a
directory that holds only the certificate authority of §15.7, so the
system trust store is not read and the password goes only to a master
with a certificate from that authority. The program logs in as
`gitolite` (`username`; on the master,
`constants/changes.py` `PB_USER`). `/change_hook` stays denied in nginx
(§4.3.4): changes never arrive over HTTP, so a web session cannot create
a change, and thus cannot select a signing policy.

The password is the file of the master. The master and the hook run on
one host, and one file on one host cannot have two owners. The file of
the change-source generator is therefore owned by the account of the
master, has mode `0440` with the group `buildbot-change-source`
(`clan-destiny.ci.buildbot-master.changeSourceGroup`), and the account
of gitolite (`services.gitolite.user`) is a member of that group.

The hook module has three assertions: its host runs gitolite; its host
runs the master, so the password arrangement cannot be enabled where it
does not hold; and the repository URL agrees with the ownership table,
as described next.

The repository that a change carries is
`git+ssh://gitolite@gitolite.kalessin.fr/<repository>`: the option
`repositoryBase`, then the `GL_REPO` of gitolite. The project of the
change is `GL_REPO`. The master builds the changes whose repository is
the URL of the ownership table for clan-destiny
(`ownership.repository`, §15.2), and the hook module asserts that this
URL starts with `repositoryBase`, because a difference of one character
would record every push and build none.

On the master, `codebases.codebaseGenerator` gives a change the codebase
`clan-destiny` when its repository is that URL. A change from another
repository gets its repository URL as its codebase, so no scheduler
accepts it.

### What one push sends

The hook sends one change for each reference that the push moved, with
the full reference name and its new tip:

| Reference update | Change sent |
|---|---|
| a branch, however it moved | `branch = refs/heads/<name>`, `revision` = the new tip, and the author, the message and the changed files of the tip commit |
| a tag | `branch = refs/tags/<name>`, `revision` = the new object, the pusher that gitolite names (`GL_USER`) as author, and nothing asked of git |
| a deletion | nothing: the zero commit names no tree |
| any other reference, such as `refs/notes/…` | nothing |

When a push gives no change, the program prints `no change to send` and
exits with 0.

**One change for each update, whatever the update was.** A fast-forward,
a new branch and a force-push that moved a reference back all send the
same thing, because the master evaluates the reference and not a commit
(§8.5): what it must hear is that the reference moved, and where to. A
change for each commit would make a new branch send the whole history of
the repository, inside a hook that the pushing client waits on, and
would need a special mark on a force-push so that a commit that nobody
pushed was not built.

The reference is sent in full: the `branch` of the change is
`refs/heads/wip`, not `wip`. Every rule that the master applies to a
reference is written over full names: the signing policies (§7.3), the
patterns of the force schedulers (§14.5), the `--ref` of the evaluator
and of the signer (§8.5, §7.4). A short name would need a prefix again
somewhere, and every place that adds a prefix is a place that can add it
twice. The name goes unchanged from the hook to the change, to the
`branch` property of the evaluation build, to the source stamp of each
machine pipeline (§9.4), and to the signing policy that it selects.

A tag is not described because the object can be an annotated tag and
not a commit, and a git failure there would lose every other reference
of the same push. No signing policy matches `refs/tags/`, so a tag is
recorded and builds nothing. The author, the message and the files of a
branch change are for a person who reads it; nothing on the master
filters on them.

## 14.2 Who may push what

Reference ownership is enforced by gitolite and is not implemented again
anywhere. The grants are maintained by hand in the `gitolite-admin`
repository, in `conf/gitolite.conf`, and nothing in this design
generates them.

Invariants: I-1 (§18).

The repositories are `destiny-core`, `destiny-config` and
`clan-destiny`. The grants have this shape, where each name in angle
brackets is a placeholder:

    @<repos> = destiny-core destiny-config clan-destiny

    repo @<repos>
        option ENV.BUILDBOT_NOTIFY = 1
        RW+ = <administrator>
        R   = <ci-identity>

    repo clan-destiny
        RW+ refs/heads/<login>/.+ = <owner>
        R                         = <owner>

    repo destiny-config
        R                         = <owner>

With the option on the whole group, changes to `destiny-core` and
`destiny-config` are recorded too, and build nothing: their repository
is not the one that the master builds (§14.1), and clan-destiny pins
both through its lock file, so a change reaches a build only through a
commit to clan-destiny that updates the lock file. With the option on
`repo clan-destiny` alone, nothing is recorded for the other two, which
is equally correct.

The `clan-destiny` and `destiny-config` pair is repeated for each machine
owner. `<owner>` is the gitolite user of the owner, the name of their
key in `keydir/`. `<login>` is the clan login of the owner, the value of
the `owner` setting of the ownership service in the inventory. The two
names can differ. The prefix must use the login, because the signing
policy `user-<login>` accepts the references under `refs/heads/<login>/`
(`refRuleOf`, in `library/nix/ci/ownership.nix`) and the force schedulers accept the same prefix
(§14.5). The inventory holds the login and not the gitolite user, which
is the reason why the lines are written by hand. A clan in which no
machine has an owner has no owner lines.

An owner gets `RW+` on their own prefix and nowhere else, so they can
push neither to `refs/heads/wip` nor under the prefix of another owner.
An owner gets read access to `clan-destiny` and to `destiny-config`,
which is one of its flake inputs. A machine owner therefore reads the
`wip` branch and bases their branch on it. §16.15 records what that
exposes.

`<ci-identity>` is the gitolite user of the shared read-only key pair of
§15.8, which the evaluator and the signer hold on their two hosts. The
grant is on the whole group, because `destiny-core` and `destiny-config`
are flake inputs of `clan-destiny` and an evaluation fetches them. It is
read only. There is no write grant anywhere in this design: nothing in
the continuous integration path pushes.

§17 checks the binding by hand, as the identities that it names: an
owner is refused on `refs/heads/wip` and under the prefix of another
owner and accepted under their own, and the continuous integration key
reads the three repositories and is refused on any push.

## 14.3 From a reference to a signing policy

The master maps the reference of a change to a signing policy with the
reference-to-policy table of §7.3, which it gets as a generated JSON
file (§4.6). `tables.SigningPolicies.select(<ref>)` returns the policy
whose reference rule accepts the reference, or nothing. The mapping
selects one thing: whether the reference has a signing policy at all,
and so whether the closure of a machine is to be signed and deployed
when it is ready.

Invariants: I-17 (§18).

It selects nothing about evaluation. There is one evaluator, it belongs
to no policy, and every machine that this clan builds is evaluated
whatever reference the change names (§8.2).

The mapping is **not** trusted, and it is not how the key is chosen. The
signer selects the policy from the reference against its own copy of the
table (§7.4 step 2), so a master that sent a push to the wrong policy
changes nothing: the signature follows the reference, or there is no
signature.

The lookup takes the `branch` of the change as it is, because it is
already the full reference name. A short name, a tag and a name with two
prefixes all select nothing.

A reference rule is a structure and not a regular expression. The
`admin` policy has the rule `literal`, which accepts exactly
`refs/heads/wip` (`ownership.adminBranch`). A `user-<login>` policy has
the rule `ownerPrefix`, which accepts a reference that starts with
`refs/heads/<login>/` and has at least one more character.

The push scheduler applies the mapping. It is one `AnyBranchScheduler`
named `push`, on the `eval` builder, for the codebase `clan-destiny`
(`codebases/clan_destiny/schedulers/push.py`). Its change filter
(`filters.push_filter`) accepts a change when its repository is the
built repository and its reference has a signing policy. Its
`treeStableTimer` is 10 seconds
(`constants/changes.py`, `TREE_STABLE_TIMER_SEC`), which collects the
changes of one push: each reference update is one change.

A reference that matches no signing policy produces no build. The change
is recorded and ignored. That is the case for `refs/heads/main`, for
any tag, and for a branch under a prefix that belongs to nobody.

A reference that matches more than one policy is an error
(`tables.Error`), and the first match is not used, because the policy
selects the signing key. The scheduler then ignores the change, and
buildbot logs the error. The rules of the generated table are disjoint
(§7.3).

## 14.4 Which machines a change builds

Every policy evaluates and builds the same machines. What the policy of
a reference narrows is which of them are signed and deployed.

Invariants: I-17 (§18).

| Signing policy | Machines evaluated | Machines deployed |
|---|---|---|
| `admin` | every machine that this clan builds (§3.5) | every machine that accepts `admin`, whose gate passed and that answers its probe |
| `user-<u>` | the same | every machine that accepts `user-<u>`, subject to the gate and the probe |

Both policies evaluate the same set, and the policy is not what decides
it: the evaluation of a configuration and its build need no signature,
so one evaluation covers the fleet whatever reference started it (§8.2).
A push under one reference therefore reports a machine that its author
never deploys to, which is the purpose: a person who breaks the
configuration of another person sees it. What a policy narrows is the
signature and the deployment. In the pipeline of a machine that the
policy does not cover, the sign step skips, and the copy, the root
registration and the deploy trigger skip with it (§9.3).

Deployment is attempted only for a signing policy, never for an
arbitrary reference, and only for a reference that is the tip at the
time the **signer** resolves it (§7.4 step 4). A reference that moved
between the evaluation and the signature is refused and not deployed
(§7.5).

## 14.5 Manual runs

There is one `ForceScheduler` for each builder that a person can reach,
with exactly one entry in `builderNames`, as §4.5.7 requires
(`codebases/clan_destiny/schedulers/force.py`, and `schedulers/force.py`
for the administrator schedulers). The name of a force scheduler is
`force-<builder>`. The pipeline builders `build-<machine>` have no force
scheduler, because they need the outputs of an evaluation.

| Scheduler | Builder | For | Branch parameter |
|---|---|---|---|
| `force-eval` | `eval` | an administrator | strict choice |
| `force-eval-<owner>` | `eval` | the owner `<owner>` | the prefix of the owner |
| `force-deploy-<machine>`, shared machine | `deploy-<machine>` | an administrator | strict choice |
| `force-deploy-<machine>`, owned machine | `deploy-<machine>` | the owner of the machine | the prefix of the owner |

A machine owner gets one scheduler for the deployment of each of their
machines and one for the fleet-wide evaluation, the second for each
owner and not for each machine. Both limit the branch to the prefix of
that owner, `refs/heads/<owner>/`, with the regular expression
`^refs/heads/<owner>/[A-Za-z0-9._/-]{1,100}\Z`. The pattern ends with
`\Z` and not `$`: buildbot uses `regex.match`, and a `$` also matches
before a final newline. Both take a full reference name, default to
`refs/heads/<owner>/wip`, and set `revision` to `None`, because the
evaluator and the signer resolve the reference themselves. The pattern
agrees with the gitolite grant of the owner (§14.2). Here `<owner>` is
the login of the ownership table.

The evaluation scheduler is for each owner because the branch is what
selects the signing policy, and the authorisation rule names the
scheduler and not the builder for the same reason (§4.5.6).

An administrator gets a fleet-wide force scheduler on the `eval`
builder, which no machine owner can reach, and the deployment scheduler
of each shared machine. Without the second, an administrator would have
to force the fleet evaluation to deploy a shared machine that was off,
which deploys all the other machines again. The branch parameter of
these schedulers is a `ChoiceStringParameter` with `strict=True`, so the
set of branches that it offers is the set that it accepts. It offers
`refs/heads/wip`, which is the default, and the `refs/heads/<owner>/wip`
of each owner of the ownership table. The first is what an owner must
not be able to name.

A forced deployment has no closure of its own. It uses the last pipeline
build of the machine on the named branch (§12), which is why an owner
can name only a branch of the owner.
