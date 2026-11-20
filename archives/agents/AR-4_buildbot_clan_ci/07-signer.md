<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 7. The signer

This section specifies which closures get the signature of a signing
policy: how a reference selects a policy and its keys, what the signer
checks before it signs, where the signer runs, what it trusts, and how
its keys are distributed, rotated and revoked.

The implementation is in two repositories:

- clan-destiny: `library/nix/nixosModules/ci/clan-signer.nix` (the signer
  host), `library/nix/nixosModules/ci/clan-signer-store.nix` (the build
  host), `library/nix/nixosModules/ci/git-credential.nix`,
  `library/nix/ci/ownership.nix` and `library/nix/ci/generators.nix`;
- destiny-core: `library/python/buildbot/signer/` (the package
  `clan_destiny.buildbot.signer`), `library/python/buildbot/common/`
  (`refs.py`, `records.py`, `wire.py`, `protocol/signer.py`) and the sign
  step,
  `library/python/buildbot/master/clan_destiny/buildbot/master/codebases/clan_destiny/steps/nix/sign.py`.

## 7.1 Signing policies and keypairs

A **signing policy** is a set of git references that have the same
trust. A **keypair** makes a signing policy visible to a machine that
knows nothing about git.

| Signing policy | References it covers | Key |
|---|---|---|
| `admin` | `refs/heads/wip`, and no other | `clan-admin-<v>` |
| `user-<u>` | every reference below `refs/heads/<u>/` | `clan-user-<u>-<v>` |

A signing policy has a reference rule, a set of machines and the names
of its keys. These are configuration. The keypair is data.
`keyNameOf` in `library/nix/ci/ownership.nix` gives the key name,
`clan-<policy>-<v>`.

A nix signature is the only assertion that a target can verify locally
with code that already exists. Thus "which signing policy produced this
closure" is encoded as "which key signed it". The set of signing policy
keys that a machine accepts is its list of accepted signing policies.
§12.4 enforces that list.

Each version of the keypair of a policy has a state in the ownership
table (§15.2): `live`, `retired` or `revoked` (§7.9). A policy has one
live version, and two during a rotation. The signer signs with the live
versions only. One keypair never serves two signing policies: the key
identifies the signing policy on the target, thus a shared key merges
the policies.

## 7.2 What the signer owns, and what it does not

The signer owns one decision that the master must not make: that a
store path is the output of a reference for a machine, and that the path
gets a signature.

The signer makes the decision in three steps:

1. the rule (`refRule`) of a policy of its own table covers the
   reference, and the machine is in the `machines` of that policy;
2. the signer resolves the reference to a commit, with its own
   `git ls-remote`;
3. the path that the caller named is equal to the path that the
   evaluator recorded for that machine at that commit.

**The signer does not evaluate.** An evaluation runs the pushed tree. If
the account that can read the signing keys runs the pushed tree, then
the code of a push can read a key with one `open()`. The file mode does
not prevent this, because the owner of the file is the reader. Thus the
evaluator (§8) is a different service with a different uid, and the
signer has no `evaluate` operation.

**The signer does not own the build.** A signature covers an output
path. The process that signs does not have to be the process that
builds, and the nix daemon runs each build in a sandbox for all uids.
Thus buildbot keeps all the orchestration of §9: the cache-status
decision, the pipeline of each machine and the copy.

**The signer does not hold the closure.** A signature is added in the
store that holds the path. The closure is in the store of the build
host, where it is built and from where it is copied (§10.1). The signer
runs on its own host (§7.7). Thus it runs `nix store sign` against the
store of the build host over `ssh-ng`. The private key stays on the
signer host, and the closure stays on the build host (§7.4 step 6).

### What this buys, and what it costs

| | Evaluation in the signer | Evaluation in its own service |
|---|---|---|
| The code of a push can read a signing key | yes, with one `open()` | no |
| The signer believes another service for "at C, M is P" | no | yes |
| A reference that moves during a build | signs the old closure | refuses (§7.5) |

The belief of row two has a cost. Its limit is that a compromised master
cannot reach the evaluator more easily than it can reach the signer. The
evaluator is a socket on the build host, behind a directory mode, a
socket group and a peer check (§8.4). The signer reads the record of the
evaluator over a connection that the signer opens (§7.5). The evaluator
is not a uid that holds a key. Thus the design accepts a belief about a
fact, and removes a path to the key. The signer could verify the fact
only if it evaluated again, in the twelve minutes of §3.2. The socket
does not limit the input of the evaluator: the evaluator evaluates every
push, also the push of a machine owner. Thus an evaluation that escapes
the evaluator controls the belief. The design accepts this (§8.1,
§16.6).

Because the signer is on its own host, there is a second belief. The
signer believes the **store** of the build host for the hash, the size
and the references of every path that it signs, because `nix store sign`
signs those values (§7.4). Nothing compares those values with the
derivation that gives the path its name: the name of an input-addressed
path comes from its derivation and not from its content, and only a
rebuild can compare the two.

**The two beliefs reach the admin policy.** A party that can make one of
them false can make the admin key sign content of its choice, for every
shared machine, and not only for the references that the party can push.
The request names the reference, the caller key is on the build host,
and the signer resolves `refs/heads/wip` correctly and then reads a
record and a store that it does not control. These parties are:

- root on the build host;
- each party that can write the record store of the evaluator, which
  includes the uid of the evaluator, and thus an evaluation that escapes
  the evaluator (§8.1);
- each trusted user of the nix daemon of the build host, which includes
  each client of a remote-builder instance that the build host serves.
  `clan-signer-store.nix` asserts that the trusted users are root, and
  the remote-builder account only when the administrator administers all
  its clients (§7.7);
- each party that controls a substituter of the build host together with
  a key in its `trusted-public-keys`;
- a build that escapes its sandbox.

None of these parties gets a key. When the build host is clean again,
the exposure ends, and no rotation is necessary. §16.6 and §16.9 record
this exposure.

## 7.3 Configuration

One JSON file, which Nix writes, holds the full signing policy table.
The file is a store path. The forced command of §7.6 names it on its
command line, as the deploy agent names its policy (§12.3). The file is
validated at build time: the `writeConfig` function of the signer
package (`library/python/buildbot/signer/package.nix`) writes the file
and runs `clan-destiny-signer --config <file> validate-config` in its
`checkPhase`. sshd gives no environment to a forced command. Thus the
`CLAN_DESTINY_SIGNER_CONFIG` variable is only for an operator who runs a
subcommand manually.

Invariants: I-2, K-2 (§18).

The model is `Config` in `clan_destiny/buildbot/signer/config.py`. It
refuses an unknown field. The fields of the signer appear one time:

| Field | Meaning |
|---|---|
| `repository` | the git URL that this signer uses to resolve a reference. It is `repository` of the ownership table |
| `buildHost` | the host that has the closure and the record of the evaluator, and how the signer connects to it: `host`, `user`, `identityPath`, `knownHostsPath` and `connectTimeoutSec` (§7.5, §7.7) |
| `lsRemoteTimeoutSec`, `recordTimeoutSec`, `signTimeoutSec` | the deadlines of §7.6 |

`buildHost.host` is the `endPoint` of the build host in the host key
table of the fleet (`clan-destiny.typed-tags.knownHosts`), because the
host key check is strict. `buildHost.user` is `clan-signer-store`.

The other fields are per signing policy, as the rows of `policies`:

| Field | Meaning |
|---|---|
| `policyName` | the policy name, for example `admin` or `user-<u>` |
| `refRule` | the references that the policy covers, in one of two forms: `{ "kind": "literal", "ref": "refs/heads/wip" }` covers that reference and no other; `{ "kind": "ownerPrefix", "prefix": "refs/heads/<u>" }` covers every reference strictly below the prefix and not the prefix itself (`RefRule` in `clan_destiny/buildbot/common/refs.py`) |
| `machines` | the machines that this signing policy can sign for. An empty set is refused |
| `keyNames` | the names of the live nix keys of this policy, oldest first, for example `[ "clan-admin-1" ]` |
| `secretKeyPaths` | the paths where sops-nix puts the private half of each key, in the same order (§7.8) |

The options of `clan-destiny.ci.clan-signer` give the values:

| Option | Default |
|---|---|
| `signingPolicies` | `signedPolicies` of the ownership table: the policies that reach a deployable machine |
| `buildHost` | `buildHost` of the ownership table |
| `knownHostsPath` | `/etc/ssh/ssh_known_hosts` |
| `connectTimeoutSec` | 10 |
| `lsRemoteTimeoutSec` | 15 |
| `recordTimeoutSec` | 30 |
| `signTimeoutSec` | 900 |

A policy of `signingPolicies` that reaches no machine gets no row,
because `validate-config` refuses an empty machine set. A policy that
the ownership table does not name fails an assertion of the module.

The evaluation budget, `gcRootsDir`, `stateDir` and `inhibitSleep`
belong to the evaluator (§8.3). The signer configuration has no record
directory, no socket and no account list: the record is on the build
host (§7.5), and sshd admits the caller by its key (§7.6). The signer
keeps no state. It reads data of the evaluator, and it writes a
signature in the nix database of the build host.

**A rule and not a regular expression.** A policy has one of two forms:
a literal reference for the shared branch, and the prefix of an owner
for all other policies. The gitolite refex of §14.2,
`refs/heads/<identity>/.+`, has the same meaning. Thus the table
contains only these two forms, and nothing needs an escape or an anchor.
A pattern needs anchors, and an alternation defeats a check that a
pattern starts with `^` and ends with `$`: `^refs/heads/(wip|x)|y$`
passes that check and matches `refs/heads/wip-sneaky`. The `$` of Python
also matches before a trailing newline. An owner prefix accepts the
prefix, a slash and at least one more character, which is the meaning of
`^refs/heads/<u>/.+$`. `refRuleOf` in `library/nix/ci/ownership.nix`
writes `admin` as the literal and each other policy as the prefix of its
owner (§15.2).

`Config` refuses a `policyName` that is not unique in the table. It also
refuses a repeated entry in the `keyNames` or in the `secretKeyPaths` of
all the rows. Two rows that name one key file are two policies that
share a keypair, which §7.1 forbids.

**The two key fields are lists because a rotation needs two entries.**
In §7.9 a policy has two live versions at the same time, and the signer
signs with the two. One entry is the usual case. The order is the order
of the key versions in the ownership table (§15.2), oldest first, thus
the two tables have the same order. A retired or revoked version is not
in this file.

`Config` also refuses a row whose two lists do not have the **same
length**, because the common order pairs the entries. If `keyNames` is
longer than `secretKeyPaths`, the signer reports a key that it cannot
sign with. If `secretKeyPaths` is longer than `keyNames`, the signer
signs with a key that it does not report. `clan-signer.nix` makes the
two lists from one list of versions (`liveVersionsOf`), thus this check
can fail only for a file that a person edited.

### One table, and an ambiguous reference is refused

There is one signer for all the policies. §7.6 gives the cost. In the
table, `refRule` is the only data that selects the key that signs. Thus
the table must give the policy of a reference without ambiguity.

**The table load proves that the rules are disjoint.** For the two
forms, three comparisons decide (`overlapping` in `refs.py`): two
literals overlap when they are equal, a literal and a prefix overlap
when the literal is below the prefix, and two prefixes overlap when one
is a path prefix of the other. The `Config` model runs the comparison
when it parses the file. Thus `clan-destiny-signer validate-config`
fails the Nix build of a table whose rows overlap, with the names of the
two policies, and no signer gets such a table. A proof for regular
expressions is difficult to write, and fails open when it is wrong. A
proof for these two forms is short, and the tests check it pair by pair.
An overlap is a build failure. Without the proof, an overlap is one
failed build for each push, which an operator cannot tell from a
reference that no policy covers.

**The count at match time stays.** `Config.select` matches `ref` against
every row and counts the matches:

- one match is the usual case, and gives the keys;
- no match is refused. A reference that no policy covers has no key, and
  the master must not ask for it (§9.4);
- **more than one match is refused, with the name of each policy that
  matched.**

The third case cannot occur with a table that loaded. It stays because a
lookup that takes the first match makes the order of the table select
the key, and a reader of the Nix configuration does not check the order
of the table. The proof and the count are two different pieces of code,
thus a defect in one is not a defect in the other.
`clan-destiny-signer validate-config` thus checks that the rules are
disjoint, the three uniqueness rules and the length rule.

The master parses its copy of the table with the same `refs.RefRule`,
and applies the same count when it routes a push (`SigningPolicies.select`
in
`library/python/buildbot/master/clan_destiny/buildbot/master/codebases/clan_destiny/tables.py`).
Thus the master usually finds an overlap first. The check of the master
does not replace the check of the signer: the master is not trusted
(§3.6), and the refusal must hold in the signer.

The copy of the master has **no signer per policy**. There is one
signer. Its address is one `signer` entry in the codebase settings of
the master (§4.6): the host, the account, and the key and the known
hosts file of the build host. It is not a column that can be different
from row to row. A row of the master has `name`, `refRule`, `machines`
and `keyNames`. The master uses `refRule` to decide if a push gets a
signature, `machines` to prevent a request that the signer refuses, and
`keyNames` for the report in the web interface. No row of the master
names a key file. The two tables decide the coverage with the same
`accepts` method of `refs.RefRule`. Thus the master and the signer agree
on the policy of a reference unless they hold different tables.

The `machines` field is defence in depth and not the primary control. It
has two readers. The orchestrator reads the same set from the signing
policy table (§4.6), and **does not ask** for a signature for a machine
that is not in the set: the sign step skips that machine with a log.
Thus a run of a reference that covers one machine of the fleet gives one
signature, and the other machines stop after their build without a
failure (§9.4). The signer refuses a request that comes for a machine
that is not in the set.

The two checks have different purposes. The check of the orchestrator
prevents noise: a request that the signer refuses makes the pipeline of
each machine out of the policy fail. The check of the signer is about
authority, and it holds when the orchestrator is wrong or compromised.
The signer refuses a compromised master that asks for a `user-<u>`
signature for a shared machine. If the signer did not refuse, the shared
machine would refuse the closure at §12.4, because it does not accept
the key of that signing policy. The three checks are cheap, and with the
three, one wrong table does not open a path.

The field has no effect on evaluation, and no other field has. An
evaluation and a build need no signature. Thus an administrator who
pushes to `wip` sees a broken machine configuration also when no
deployment follows, and so does a machine owner who pushes to their own
branch (§8.2). The design does not limit what a policy can evaluate. The
`machines` field limits what a policy can sign for.

## 7.4 The sign request

The signer is the forced command of a key of the build host (§7.6). The
sign step opens one ssh session per machine, and writes one request on
the standard input of the session as one JSON line (§13.12). The signer
writes one line on its standard output and exits: status 0 with
`sign-done`, and status 1 with `failure`
(`clan_destiny/buildbot/common/protocol/signer.py`). A line has no
length prefix. Thus the signer reads a maximum of 8 KiB
(`wire.MAX_REQUEST_BYTES`) and one more byte, and refuses a longer
request. The newline that ends a request of exactly 8 KiB is the
additional byte, thus that request is accepted. The signer also refuses
an empty session.

Invariants: I-2, I-3, I-4, I-5 (§18).

    {"v":1,"op":"sign","ref":"refs/heads/wip",
     "machine":"nsrv-sfo-quark",
     "toplevel":"/nix/store/...-nixos-system-nsrv-sfo-quark-25.11"}

The model of the request constrains each field (`wire.py`): `ref` is a
full reference name below `refs/heads/`, `machine` is a lower-case host
name of 64 characters or less, and `toplevel` has the form of a store
path.

The signer does these steps in order (`_sign` in
`clan_destiny/buildbot/signer/serve.py`):

1. sshd lets only the key of the build host reach the signer, which is
   the forced command of that key. sshd decides this before the signer
   starts (§7.6);
2. the signer selects the signing policy whose `refRule` covers `ref`,
   and refuses when no row covers it or when more than one row covers it
   (§7.3). It also refuses when it cannot read a key file of the row
   (§7.8);
3. the signer refuses the request unless `machine` is in the `machines`
   of that policy;
4. the signer resolves the reference itself, from the signer host, with
   the read-only credential of §8.5:

       git ls-remote --exit-code <repository> <ref>

   and uses the commit of the line whose **reference name column** is
   exactly `ref` (`refs.resolve`);
5. the signer reads the record of the evaluator for that commit from the
   build host, with its own key (§7.5), and refuses unless the path of
   the record for `machine` is equal to `toplevel`;
6. the signer runs, one time for each entry of the `secretKeyPaths` of
   that policy,

       nix store sign --store ssh-ng://clan-signer-store@<build host> \
         --key-file <that entry> --recursive <toplevel>

   with the key of the signer and the strict host key check of §7.7 in
   `NIX_SSHOPTS`. Then it answers `sign-done` with the commit that it
   resolved, the path, and the names of the keys that signed. Usually
   there is one key name. During the rotation of §7.9 there are two.
   The signatures of a path are a set, thus the closure has the two
   signatures.

A refusal is a `failure` line with the reason in `error`. The signer
cuts a long reason so that the line fits in one line of a buildbot log
(`wire.clamp_error`). The journal of the signer host keeps the full
text.

The key file of step 6 comes only from the row that step 2 selected.
One account reads the keys of all the policies. Thus this one assignment
keeps a request for one policy away from the key of another policy.
§13.6 keeps the selection in one function, `Config.select`, and `sign`
in `clan_destiny/buildbot/signer/sign.py` takes the key files from the
selected row only. Check 58 of §17 tests this directly.

**The request has no commit.** A commit in the request is a lookup key
that the caller selects. The caller is the master, the master is not
trusted (§3.6), and the record store keeps the last thirty commits of
each reference (§8.6). A commit from the caller would let a compromised
master get a new signature on any closure of those records. Step 4
removes the choice. The cost is the moved reference of §7.5.

**The request has no store and no record**, for the same reason.
`nix store sign` reads the hash, the size and the references of each
path from the store that it is given, and signs exactly those values, in
`CmdSign::run` of nix (`src/nix/sigs.cc:122-143`). Thus the party that
answers for that store selects what a signature covers. If the sign step
forwarded its own daemon socket, or sent the path information with the
request, a compromised master could get the real name of a closure
signed with a hash of its choice. A target verifies that signature
against the content that it fetched under that name, thus the signature
would be a forgery in all respects but the key. A record in the request
has the same defect: it is the statement of the caller about the output
of a commit. Thus the signer opens the two connections itself, with a
key that the build worker cannot read, to a host whose key it checks
(§7.7). The request has no field that can name a store or a record: an
unknown field is a decode error, and the signer does not ignore it
(§13.12).

The **reference name column** of step 4 is necessary.
`git ls-remote <repo> <pattern>` matches the pattern against the *end*
of every reference name. Thus `refs/heads/wip` also matches
`refs/heads/<u>/refs/heads/wip`. The gitolite refex of a machine owner
(§14.2) permits that name. If the resolver ignored the column, an owner
could create that reference, and then select the commit of `wip` or
break every resolution of `wip`. The evaluator and the signer use the
same resolver, which filters on the column (`_commit_of` in
`clan_destiny/buildbot/common/refs.py`). The resolver refuses when no
line or more than one line has exactly the name, and when the first
column is not a commit id.

Step 2 selects the key, and the request cannot change the selection. The
caller names a reference and a machine. The signer reads the policy of
that reference, and thus the key, from its own table. A request for
`refs/heads/wip` is signed under `admin` or it is refused, and no field
of the request moves it to a different policy. The protocol cannot
express a request to sign a user branch under `admin`.

`--recursive` is mandatory for `nix store sign`. A signature covers one
store object and its direct references. The fingerprint is
`"1;" + storePath + ";" + narHash + ";" + narSize + ";" + sortedDirectReferences`,
in `ValidPathInfo::fingerprint` of nix
(`src/libstore/path-info.cc:49-56`). The verification is inductive, one
signature per path, and is not a chain over the closure. A signature on
the toplevel only leaves all the other paths of the closure unsigned,
and the copy of §10.1 then fails.

A signature needs no privilege. The `performOp` function of the daemon,
`case WorkerProto::Op::AddSignatures` (`src/libstore/daemon.cc:948-955`),
has no trust check, by design. Thus the signer needs read access to its
key file and, on the build host, the connection of an allowed user that
the daemon does not trust.

The store is `ssh-ng` and not `ssh`. `RemoteStore::addSignatures`
(`src/libstore/remote-store.cc:851`) sends the operation over the worker
protocol. The legacy `ssh://` store does not implement the operation,
and the base class refuses it as unsupported, in `Store::addSignatures`
(`src/libstore/include/nix/store/store-api.hh:887-890`).
`nix store sign` evaluates against the store that it is given unless
`--eval-store` gives a different store, in `EvalCommand::getEvalStore`
(`src/libcmd/command.cc:159-164`). Thus the command does not use the
daemon of the signer host, and the `clan-signer` account is not in
`allowed-users` there.

The missing trust check has a consequence for each reader of signatures.
`LocalStore::addSignatures` (`src/libstore/local-store.cc:1642-1657`)
inserts the strings that it gets and commits, with no verification. The
operation has no trust check, while adjacent operations have one (the
cases `WorkerProto::Op::VerifyStore`, `daemon.cc:941`, and
`WorkerProto::Op::AddBuildLog`, `:1056`, of `performOp`). Thus a local
user can attach a string whose name part is `clan-admin-1` to a path
that the user built. A verifier must verify the signature, and must
never compare the name part. §12.4 obeys this rule.

A signature on a path that a different key already signed is harmless,
because the signatures are a set. A path that was substituted from
`cache.nixos.org` gets a second signature.

The sign step (`Sign` in `steps/nix/sign.py`) sends the request with the
ssh command line of §12.8. It fails the build when the answer does not
decode, when the answer is `failure`, and when the answer is `sign-done`
with an exit status that is not 0. A `failure` answer goes to a
`refusal` log of the step. On success the step records the key names in
a build property, and the copy, the root registration and the deploy
trigger run only if that property is set (§9.4).

## 7.5 The record, and the reference that moved

The record belongs to the evaluator (§8.6). It is one file per commit in
a directory that the evaluator owns on the build host. The group of the
directory can read it. The record holds the source path of that
evaluation and a mapping from machine to path. The signer reads the
record over ssh, as `clan-signer-store`. The forced command of that
account answers `read-record <commit>` with the content of the record,
or exits 3 when there is no record (§7.7). The signer compares. It never
writes a record, and it has no record store of its own.

Invariants: I-4, K-6 (§18).

**"Absent" and "not readable" are different answers.** Exit status 3
means that there is no record, and the signer reports it as shown below.
All other results are a failure whose message names the build host:
status 255 of ssh for a host that is not reachable or a key that is
refused, a refusal of the forced command (status 2), a record that the
build host cannot read (status 1), an answer that does not parse, an
answer larger than 64 KiB, an answer after `recordTimeoutSec`, and the
record of a different commit. A transport failure must not look like a
missing record: a missing record makes an operator look for a push that
did not occur (`read_record` in
`clan_destiny/buildbot/signer/build_host.py`). The signer reads the
answer while it arrives, and stops when the answer is larger than
64 KiB (`run_bounded`). Thus a build host that sends data without end
uses a bounded quantity of memory on the signer host.

**The signer ignores an unknown field in a record, and refuses one in a
request.** The evaluator and the signer are on two hosts, and can run
two revisions. The signer reads two fields of a record, the commit and
the path of one machine, and compares the two exactly. Thus an unknown
field cannot increase what the signer signs. The request is the opposite
case: it comes from the party that the design does not trust, and the
caller would believe that the signer obeys an ignored field (§7.4). Thus
a change to the request must be delivered to the build host, the signer
host and the master together (§20.2).

**The record is a fact, not a decision.** "At commit C, machine M is
path P" is true for all readers or for none. Thus one directory serves
all the policies, and no data in it says who can sign. The policy stays
where it is enforced: the `refRule` and the `machines` of §7.3, and the
accepted-key table of §12.4. This is the reason for one record store for
all the policies, and also the reason for one signer for all the
policies (§7.6).

The signer refuses a sign request whose record is missing. It does not
evaluate again. A signature must follow from an evaluation, and the only
way to get an evaluation is that the master runs the evaluation step
again. The signer also refuses a request for a machine that the record
does not name. The evaluator writes the record one machine at a time
while the evaluation runs. Thus that machine failed to evaluate at that
commit, or the evaluation did not get to it yet, and the refusal gives
the two causes.

### The moved reference

Two resolutions of one reference, some minutes apart, can give different
commits. The evaluator resolves `R` to `C1` when the run starts. The
signer resolves `R` again when the build of the machine completes, and a
push can move `R` to `C2` between the two. The signer then looks for a
record of `C2`, and one of three results occurs:

- there is no record, because `C2` is not evaluated yet, or its
  evaluation did not get to that machine. The signer refuses the request
  for a missing record;
- there is a record, and its path for that machine is not the path of
  this build, because the push changed that machine. The signer refuses
  the request for a mismatch;
- there is a record, and its path for that machine is the path of this
  build, because the push changed a different machine. The signer signs,
  and `sign-done` names `C2`, the commit that the signature is for, and
  not `C1`.

The first two results fail **the build of that machine at its sign
step**. The push that moved the reference evaluates, builds and signs in
its own run. The failure is harmless, corrects itself, and shows as one
failed step with the text of the signer. The third result is not a
failure: the path is the current output of the reference, which is the
property that the signature asserts. A force-push is the clearest cause
of the first two results. An ordinary push to a busy branch can give
each of the three.

The alternative is to accept a commit from the caller. That removes the
race, and changes the meaning of the signature from "the output of this
reference" to "a closure that this reference produced in one of its
last thirty runs". No check on a target limits the age of a closure
(§16.1). Thus this is the one place that keeps freshness: the signer
refuses a stale reference when it signs, and there is no check at
activation.

## 7.6 The forced command

Invariants: I-6, I-11, L-1 (§18).

The signer has four objects, one time for the clan, all on the signer
host (§7.7). `nixosModules/ci/clan-signer.nix` declares them.

- A system user `clan-signer` (§15.1). destiny-config supplies its uid
  and gid through the user and group table. The user is a member of the
  group that reads the read-only git credential of §8.5
  (`clan-destiny.ci.git-credential.group`, by default `clan-destiny-ci`).
  The user has **no home** and **a real shell**. sshd runs a forced
  command through the shell of the account, and the shell of a NixOS
  user defaults to `nologin`: in nixpkgs, `users.users.<name>.shell`
  (`nixos/modules/config/users-groups.nix:259-262`) defaults to
  `pkgs.shadow`, whose `shellPath` is `/bin/nologin`
  (`pkgs/by-name/sh/shadow/package.nix:145`). That shell refuses every
  request before the signer starts, with a message about the account and
  not about the key. The ssh store server of nixpkgs sets a shell for
  the same reason (`nixos/modules/services/misc/nix-ssh-serve.nix:64`).
  The user is not in `allowed-users` on that host, because none of its
  operations use the daemon of that host (§7.4).
- One line in the `authorized_keys` of that account:

      restrict,command="/nix/store/...-clan-signer-serve" ssh-ed25519 AAAA...

  The public key is the public half of the generator
  `clan-destiny-signer-sign-request-key` (§12.8). The key has no
  comment. The command is a script that exports the git environment of
  §8.5 (`GIT_SSH_COMMAND` for the credential, `GIT_CONFIG_NOSYSTEM=1`
  and `GIT_CONFIG_GLOBAL=/dev/null`) and then executes
  `clan-destiny-signer --config /nix/store/...-clan-signer.json serve`.
  It is a script and not the binary, because sshd gives no environment
  to a forced command. The script and the configuration are store paths,
  for the reason of §12.3: during a switch that is not complete, the
  system profile changes, and a forced command must be a fixed program.
- The private half of each signing policy keypair, which sops-nix puts
  on the host (§7.8), and the private half of the key of the signer for
  the build host, the generator `clan-destiny-signer-build-host-key`
  (§12.8). `clan-signer` owns them all with mode 0400.
- The configuration of §7.3.

The signer package (`library/python/buildbot/signer/package.nix`) puts
`git`, `nix` and `ssh` on the `PATH` of its programs, because sshd runs
a forced command with a minimal environment.

**There is no unit, no socket and no state.** sshd runs the signer one
time per request, the process ends with its answer, and no process of
the signer runs between two requests. This is a requirement of the
design: the signer host is hardened separately (§7.7), and the signer
adds an account and a key line to it, not a service.

**There is no home.** A system user with no home gets `/var/empty`,
which belongs to root and is not writable, and the forced command needs
no home. The two ssh invocations, the record read and the store
connection of nix, get `-F /dev/null` and a named known hosts file, and
with `-F` ssh does not create `~/.ssh`. `git ls-remote` reads no
per-user file when the global configuration is `/dev/null`.
`nix store sign` on a store path over `ssh-ng` uses none of the caches
of nix: the fetcher, evaluation and registry caches are for evaluation,
which this command does not do, and the narinfo disk cache is for the
HTTP binary cache store only (nix,
`src/libstore/http-binary-cache-store.cc:68`). The missing home gives
the "no other line" property of the subsection "Who may reach it": sshd
also reads `~/.ssh/authorized_keys`, and a process of this account could
write an unrestricted key for itself there.

The signer takes no sleep lock. The signer host does not suspend. The
build host can suspend. The two connections of the signer to the build
host, the record read and the signature in its store, occur while the
`ssh` command of the sign step waits for the answer, and that command
holds the sleep lock of the build host (§6.4).

No other account on the signer host can read the private keys, and the
keys are not on the build host or on the master host. A compromise of
one of those two hosts does not let it make a signature by itself.

### One signer and not one per signing policy

The design assumes a compromised master (§3.6), which has command
execution as `buildbot-worker` on the build host (§16.3). If that
account could read the keys of a signer, each signing key would be one
`open()` away from it. `Op::AddSignatures` has no trust check (§7.4),
thus nothing more would prevent a signature on an arbitrary closure for
an arbitrary machine under `clan-admin-1`. Thus the boundary is a host
and not a uid: the keys are not on the build host, and `buildbot-worker`
holds a key whose forced command is the signer. That account can ask,
and the checks of §7.4 decide.

A uid **per signing policy** is a different question. The design does
not use one, because it gives too little for its cost.

What a uid per policy does not give:

- it does not decrease what a compromised master can request. The key
  comes from the row that the reference selected, never from the request
  (§7.4 step 2). Thus a process per policy refuses exactly what one
  process refuses;
- it does not defend against root on the signer host. §16.9 accepts that
  exposure, and all the keys are on that host in the two designs;
- it does not defend against a defect in the signer, because each
  instance runs the same code.

What a uid per policy gives, and the design does not take:

- **the selection of a wrong key is structurally impossible.** A process
  per policy holds the key material of one policy, thus no defect in it
  can reach the key of another policy. With one process, the process
  holds all the keys and must select correctly for every request, also
  during a rotation, when a policy has two live key files (§7.9). One
  function and the tests of §13.6 carry that obligation;
- a configuration error has a smaller effect. A wrong sops `owner` or an
  incorrect group membership exposes one key and not all the keys.

The cost, per machine owner, is: a uid and a gid that are allocated
manually in destiny-config (§15.1), an account, a key line, and a sops
secret with its own owner. The account name would also come from a
login, and nixpkgs aborts the evaluation for an account name of 32
characters or more
(`nixos/modules/config/users-groups.nix:149`), thus a long login would
need a shorter policy name.

The design accepts this trade for `admin` and a small number of owners,
which the operator adds in the configuration of the clan. The trade is
wrong if the policies are numerous, or if a person other than the
operator can add one. §16.9 records the isolation that the design does
not have.

### Who may reach it

There is one control, and sshd applies it: the key. The caller key of
the build host reaches `clan-signer`, with the signer as its forced
command. The `authorized_keys` of that account has no other line: the
line is in `/etc/ssh/authorized_keys.d/clan-signer`, which the system
generates, and the account has no home for a second file. `restrict`
removes the terminal, the forwarding and the user rc file.

The control has a limit: it is not a defence against the threat that the
design assumes. A compromised master runs commands as `buildbot-worker`,
which can read the caller key. The checks of §7.4 and the keys that the
master cannot read are the limit. There is no `from=`, for the reason of
§12.3: the forced command limits what the key can ask for, and the
signer limits what the key can get.

### Concurrency, deadlines and what is visible

**sshd gives the concurrency.** Each request is a process. Thus when a
run of the fleet completes many machines at almost the same time, the
signer signs them in parallel, and a slow `git ls-remote` delays the
pipeline of its own machine only. There is no lock: the signer writes
nothing on its own host, and the daemon of the build host serialises the
writes to its database.

**Each subprocess has a deadline** from §7.3: the reference resolution
(`lsRemoteTimeoutSec`), the record read (`recordTimeoutSec`) and the
signatures (`signTimeoutSec`). The signatures have one budget for all
the keys of the policy. With one budget for each key, a rotation could
exceed the deadline of the caller. The two connections to the build host
also have the connect timeout of ssh (`connectTimeoutSec`). sshd gives
no deadline to a forced command. Without these deadlines, a connection
that hangs holds the build step of the caller until the timeout of the
caller, and the caller reads a closed session and not the refusal of the
signer. The deadline of the sign step is explicit: `SIGN_DEADLINE_SEC`,
1200 seconds, is its `timeout` and its `maxTime` (§9.4).
`clan-signer.nix` asserts that the sum of `lsRemoteTimeoutSec`,
`recordTimeoutSec`, `signTimeoutSec` and two times `connectTimeoutSec`
is less than 1200. Thus the structured refusal always arrives first. The
sum of the defaults is 965.

**No process is resident.** The request that needs a key file finds that
it is missing, because `Config.select` checks the key files of the
selected row for every request. The signer refuses that request with the
name of the policy and the path, and signs for all the other rows
(§7.8). `clan-destiny-signer check`, run as `clan-signer` after a
deployment, lists every row, and gives the reason for each row that
cannot sign. It exits with a failure when a row cannot sign. The module
puts a `clan-destiny-signer` command on the `PATH` of the host, with the
table and the git environment already set. Thus
`sudo -u clan-signer clan-destiny-signer check` is the full invocation.
`clan-destiny-signer resolve <ref>` shows the policy and the commit of a
reference, and signs nothing. No line in the journal reports a missing
key at deployment time.

**There are two logs.** The standard error of the signer goes back
through the session, thus the build log of the caller has a refusal in
the words of the signer. The same lines go to the journal of the signer
host, through `/dev/log`, because the design does not trust the caller
with the record of each request and each signature. The log line of sshd
records the key of every session.

Because of the separation, the keys cannot be stolen from the build host
or through the master: neither has an account on the signer host. Thus a
compromise of one of them gives no key, and when the host is clean
again, the exposure ends with no rotation. The separation does not stop
root on the build host from getting admin signatures: the caller key,
the record and the store are all on that host. For the duration of that
compromise, the build host is a signing oracle for every shared machine
(§7.2, §16.6, §16.9). The separation is also not a defence against a
local privilege escalation on the signer host: every signing policy key
is there and one uid reads them all, thus root on that host holds all
the keys (§16.9).

## 7.7 Placement

The signer runs on the signer host, a host of its own. The closure and
the record stay on `wks-sfo-wintermute`, the build host (§3.1).

Invariants: I-5, I-6, I-11, I-18 (§18).

**Not the build host.** The build host is the one host where the master
has command execution (§16.3), and it runs the derivations of every
machine owner (§16.16). Keys on that host would be one local privilege
escalation away from `buildbot-worker`, or from a build that escaped its
sandbox. With the signer on its own host, a compromise of the build host
reaches what `clan-signer-store` can do there: a signing oracle for the
duration of the compromise, and not a copy of the keys. The oracle
reaches the admin policy for every shared machine (§7.2, §16.9).

**Not a buildbot worker on the signer host.** The master drives a
worker, and the design assumes a compromised master (§3.6). A worker on
the signer host would give the master command execution on the host that
holds the keys, and would leave only a uid boundary between the master
and the keys. It would also divide the pipeline of each machine between
two workers, because all the steps of one build run on one worker
(§9.3). And the closure would still be on the build host.

**Not the evaluation.** An evaluation on the signer host would remove
the belief of §7.2, and would put the pushed code on the host that holds
the keys, which §7.2 prevents. It would also move the evaluation time of
§3.2 to the signer host.

### The two connections, and who opens each

| From | To | Account | Key (§12.8) | Forced command | For |
|---|---|---|---|---|---|
| the build host, as `buildbot-worker` | the signer host | `clan-signer` | `clan-destiny-signer-sign-request-key` | `clan-destiny-signer serve` | the sign request of §7.4 |
| the signer host, as `clan-signer` | the build host | `clan-signer-store` | `clan-destiny-signer-build-host-key` | `clan-destiny-signer-store` | the record of §7.5, and the store of §7.4 step 6 |

The worker module of the build host declares the generator of the first
key, and the signer module declares the generator of the second key.
Thus each private half is only on the host that uses it.

**The signer opens the second connection, never the caller.** This is
the property that §7.4 needs: the store that a signature is made
against, and the record that it is compared with, must answer to the
signer and not to the party that asks. The caller key and the store key
are two keypairs and not one, for the reason that §12.3 gives for the
deploy keys: each private half is on the host that uses it, and one key
for the two directions would put the access of the signer to the build
host on the build host.

`clan-destiny-signer-store`
(`library/nix/nixosModules/ci/clan-signer-store.nix`, and `dispatch` in
`clan_destiny/buildbot/signer/store.py`) compares `SSH_ORIGINAL_COMMAND`
word for word, and answers two requests:

- `nix-daemon --stdio`, which an `ssh-ng` store sends, in
  `SSHStore::openConnection` of nix (`src/libstore/ssh-store.cc:227-228`).
  The process replaces itself with the daemon binary that the NixOS
  module names on the command line (`--nix-daemon`, the `nix-daemon` of
  `config.nix.package`), with those two words and no others. An `ssh-ng`
  URI with `remote-store` set appends `--store <uri>`, and the command
  refuses that. Thus the signer cannot be pointed at a different store
  on the build host;
- `read-record <40 hexadecimal characters>`, which answers the record of
  that commit from the record store that the module names on the command
  line (`--records-dir`), or exits 3 when there is none. It exits 1 when
  the record exists and is not readable.

All other commands exit 2, with a message that gives the two allowed
commands. The `authorized_keys` line of the account has `restrict`. The
module asserts that the evaluator runs on the same host, because without
it there is no record to read. The account is an allowed user of the
daemon of the build host and not a trusted user, and it is in the group
that reads the record store (`recordsGroup` of the evaluator, §8.6). Its
uid and gid come from the user and group table of destiny-config
(§15.1). Its home is `/var/empty`, thus `nix-daemon --stdio` reads no
user `nix.conf` that could name a different store.
`nix-daemon --stdio`, run by an account that is not root, processes the
session itself and opens the daemon of the build host as that account,
in `runDaemon`, the `StdIO` case (`src/nix/unix/daemon.cc:513-530`). The
`Trusted` value that it gives to its own processing is not authority:
every operation gets to the real daemon as `clan-signer-store`, and the
daemon applies the rules of a client that is not trusted. An `ssh-ng`
store that `nix.sshServe` serves relies on the same behaviour (nixpkgs,
`nixos/modules/services/misc/nix-ssh-serve.nix`).

**The host key check is strict, in the two directions.** The sign step
uses the ssh options of §12.8 against the known hosts file that the
build host generates. The signer uses its options against the file of
its own host: directly for the record read, and through `NIX_SSHOPTS`
for the connection of nix. nix puts `NIX_SSHOPTS` after the host name
and before the options that it adds itself, in
`SSHMaster::addCommonSSHOpts` (`src/libstore/ssh.cc:95`). The options
are `-F /dev/null`, `BatchMode=yes`, `IdentitiesOnly=yes`,
`StrictHostKeyChecking=yes`, the named `UserKnownHostsFile`,
`GlobalKnownHostsFile=/dev/null`, `ConnectTimeout` and `-i` with the key
of the signer (`BuildHost.ssh_options` in `config.py`). `-F /dev/null`
removes the configuration files and not the global host key files: ssh
continues to read `/etc/ssh/ssh_known_hosts` and
`/etc/ssh/ssh_known_hosts2` by default (ssh_config(5), OpenSSH 10.6p1),
and accepts the host when one of the files that it read has its key.
Without `GlobalKnownHostsFile=/dev/null`, a `knownHostsPath` other than
`/etc/ssh/ssh_known_hosts` adds keys and replaces none. One list of
options serves the two connections, thus they cannot become different.
nix splits the variable with the quoting rules of a POSIX shell, in
`getNixSshOpts` (`src/libstore/ssh.cc:57-67`) and `shellSplitString`
(`src/libutil/strings.cc:45`). The signer writes the variable with the
inverse function, `shlex.join`, thus a path is one word for all
contents. The store URI has no `ssh-key` parameter, and without that
parameter nix adds no `-i` of its own.

**The signer host is on the path of every signature.** When it is down,
every sign step fails with the error of ssh, and every pipeline stops
after its build. The builds stay. When the host is back, a rebuild of
the evaluation finds them `local` and only signs (§9.1). The tailnet
policy must let the build host reach the ssh port of the signer host,
and the signer host reach the ssh port of the build host (§15.5). A
recursive signature is two round trips between the two hosts for each
path of the closure: one to read the path and one to sign it. The
default of `signTimeoutSec` is for that cost.

**The signer host protects the keys.** The design requires the account
and the key line of §7.6 on the host, and these conditions, which
`clan-signer.nix` asserts:

- the host is not the build host and runs no buildbot worker, thus the
  master has no command execution on it;
- the host runs no buildbot master, the component that the design
  assumes compromised;
- the host runs no evaluator, thus no pushed code runs on the host that
  has the keys;
- the host accepts the `admin` policy and no other (§15.2), because a
  party that can have a closure activated on the host holds all the
  keys;
- each policy of `signingPolicies` is in the ownership table;
- the request budget of §7.6 is less than the deadline of the sign step;
- the build host has an `endPoint` in the host key table.

The master module also asserts that its `signer.host` is not the build
host and has an `endPoint` in the host key table. §16.24 records the
exposure of the signer host.

**The trusted users of the build host are part of the trusted base of
the signer**, for the reason of §7.2. Thus `clan-signer-store.nix`
asserts the content of `nix.settings.trusted-users` on the build host:
root, and the remote-builder account (`nix-builder`, the `userName` of
`library/nix/clanServices/remote-builder/default.nix`) only when every
client of every remote-builder instance that the build host serves is a
machine of the administrator, which is a machine with no owner in its
ownership row (§15.2, `isAdminClass`). A trusted-users entry of a
different kind, also a group entry such as `@wheel`, or a client with an
owner, fails the evaluation of the build host. The message names the
entry and the clients. The remote-builder clients stay in the trusted
base of the signer while the build host serves them (§16.5, §16.6).

**A second signer is possible, and the design does not use one.** To
move one policy to a different host changes nothing in §7.4: it is a
second signer with a table of one row, which the `signingPolicies`
option permits. But the master would need the address of the signer per
row, and §7.3 keeps the address as one value. `admin` and a small number
of owners do not need it.

## 7.8 Key material and its distribution

Invariants: I-6, K-7 (§18).

The two halves of each signing policy keypair are clan vars. One shared
generator per signing policy and per version makes them. Its name is
`clan-destiny-signing-policy-<policy>-<v>` (`signingPolicyKey` in
`library/nix/ci/generators.nix`), and its script is

    trim() { awk '{ gsub(/^[[:space:]]+|[[:space:]]+$/, ""); printf "%s", $0 }'; }

    nix-store --generate-binary-cache-key <key name> secret-key public-key

    trim <secret-key >"$out/secret-key"
    trim <public-key >"$out/public-key"

`nix-store` writes outside `$out`, and the trimmed copies go into
`$out`. Thus the values in the repository have no surrounding
whitespace. The trim is necessary: the public half is read at evaluation
time and put into `nix.settings.trusted-public-keys` and into the
accepted-key table of a target, and an additional character there makes
every verification on that machine fail with an error that does not
mention whitespace. The private half needs the trim less, because
`nix store sign` trims a `--key-file` itself.

The script uses `printf "%s"` and **not** `print`. `print` appends
`ORS`, thus it adds a trailing newline that
`nix-store --generate-binary-cache-key` did not write, and the stored
value is then not byte-identical to the output of that command. The two
values are one line each with no internal whitespace, thus a trim of
each line is equal to a trim of the full file.

`gawk` is in `runtimeInputs`, with `nix`, because the `PATH` of a
generator is `runtimeInputs` and coreutils and nothing else (clan-core,
`modules/clan/export-modules/generic-generator.nix:329`), and `awk` is
in neither.

The generator has two files: `secret-key`, a secret that is deployed,
and `public-key`, with `secret = false`. It has `share = true`, because
a signing policy has one keypair for the clan and not one per machine.
`clan-destiny-backups-ca` in `library/nix/nixosModules/backups.nix` has
the same form for the public key of the backups certificate authority.

The **private** half is deployed only to the signer host. There,
sops-nix installs it with `owner = clan-signer` and `mode = "0400"`,
thus no other uid can read it. Only
`nixosModules/ci/clan-signer.nix` declares the generator, and this keeps
the private half on that host: a shared generator sends its secret files
to every machine that declares it (§15.8). The signer gives that path to
`--key-file` directly. The module declares the generators when its
`enable` option is set, with the account that owns their private halves
(§15.8).

The module declares the generators of the **live** versions only. Thus a
version with the state `retired` or `revoked` (§7.9) has no generator on
the signer host, sops does not install its private half at the next
activation of that host, and the table of the signer does not name it. A
key leaves the host in this way: by a change to the ownership table and
a deployment. It does not leave by the deletion of a file below
`/run/secrets`, which sops-nix installs again at every activation and
every boot.

One owner for the keys of all the policies is the result of §7.6 on the
file system. `buildbot-worker` and the master are kept away from the
keys because they have no account on that host. The mode does not
separate the policies from each other.

The key is not in `nix.settings.secret-key-files`, and this is a
constraint. One reason is that the setting is for the daemon, and the
daemon silently ignores a value that a user who is not trusted gives as
a client (§5.4). Thus the signer always signs explicitly.

The primary reason is §12.4 step 4. `getDefaultPublicKeys` of nix
(`src/libstore/keys.cc:18-26`) adds the public half of every readable
`secret-key-files` entry to `trusted-public-keys`, and the daemon signs
every path that it builds locally with those same keys, from
`DerivationBuilderImpl::registerOutputs`
(`src/libstore/build/derivation-builder-impl.cc:641`) into
`Store::signPathInfo` (`src/libstore/store-api.cc:1254-1265`). Thus a
signing policy key in that setting, on a machine that is also a deploy
target, would give every local build on that machine a signature that
the signing policy check of the agent accepts. The signer host is such a
machine, and so is every host that could get a key by error. The error
would cost most on the build host, where `buildbot-worker` is in
`allowed-users` (§5.4), and the keys are not on that host. The agent
gives `--option secret-key-files ""` against the same hazard
(`clan_destiny/deploy_agent/provenance.py`). The two measures are
independent: each one closes the path, and neither is a reason to remove
the other.

For every request, the signer makes sure that the key files of the
selected policy exist and are readable, and gives a clear message if one
is not (`Policy.check_keys`). A secret var that was never generated is
silently removed from the sops configuration, and its consumer gets
`/no-such-path` (§11.2). Without this check, the signature would fail
with an unclear error from `nix`.

**A policy whose key is not readable is disabled, and all the other
policies continue to sign.** The signer refuses the requests of that
policy, with the name of the policy and the path, and serves every other
row. A refusal of the full table would let one var of one policy, not
generated, stop the signatures of the clan until a deployment. That is
the one place where one signer for all the policies could decrease
availability. `clan-destiny-signer check` lists a row that is disabled
in this way, with the name of the policy and the path, thus an operator
can see the state before a build needs it (§7.6). `validate-config` does
**not** do this check: it runs in a Nix build, where no secret is
deployed, and every row would show as disabled. It checks the table
rules of §7.3 and nothing on the file system.

A clan var, and not a file that a person generates, has one consequence.
The encrypted private key is in the repository, and thus in its history.
A retired or revoked key stays recoverable by each party that can
decrypt the repository at that commit: the operator and the machines.
Each of them can already deploy arbitrary closures, thus this is not a
new exposure. It is the reason why a revoked key is trusted for nothing
on all hosts (§7.10), and is not only absent from the signer host. The
advantage is that the generation and the backup use the mechanisms that
the clan already uses.

**A version is never generated again in place.**
`clan vars generate --regenerate` on the generator of a signing key
would put new key material under a key name that every target already
trusts for the old material. Each target would then refuse what the
signer signs, also the deployment that carries the new public half, and
a target of the `admin` policy would be reachable only with
`clan machines update`. A new key is a new version (§7.9).

Every machine can read the **public** half at evaluation time, because a
shared var that is not secret is in the repository in clear text.
`publicKeyOf` in `library/nix/ci/ownership.nix` reads it with
`clanLib.getPublicValue`, and does not compose the path: clan-core owns
the layout and documents it as an internal detail that can change
(`lib/get-public-value.nix`), and the `default` argument of the function
gives the message for a missing var. `lib.removeSuffix "\n"` wraps the
call, because `getPublicValue` returns the result of
`builtins.readFile` without a strip (clan-core,
`clanServices/syncthing/default.nix:148`, uses the same wrapping). With
the generator above the wrapping is redundant. It stays, because
something other than its generator can write a var, and the failure that
it prevents is silent at this layer and visible only on the machine.

**The read is in the ownership table, not in the signer module.** §15.2
holds the key versions, because the accepted-key table of a target is
built from them, and a rotation that only the signer knows would deploy
a key that nothing accepts. The public halves of those versions are
fleet data for the same reason, thus they are read at the same layer.
The result is that no host other than the signer host reads data of the
signer module, except its account name, which the master uses to
connect. A machine that only verifies a signature reads the ownership
table, and imports nothing of the signer for the public halves of the
policies that it accepts.

A missing public half is a `throw`, and the throw is lazy.
`clan vars generate` evaluates only
`config.clan.core.vars.generators.*` and `.finalScript` (clan-core,
`clan_lib/nix_selectors.py:191-199`, `:277`), and no generator of §15.8
reads a public half. Thus the generator that makes the key does not need
the key to exist. The `throw` blocks the `system.build.toplevel` of
every deployable machine, because `trusted-public-keys` is forced when
`nix.conf` is built. Thus a policy that is added without its var, or
step 1 of §7.9 committed before `clan vars generate`, fails the
evaluation of all those machines and not of one machine. §16.23 records
that.

A file that git does not track reads exactly as a missing file. The read
gives `self` as the flake, because it occurs at the flake level, where
there is no machine evaluation that can give a directory. A module would
use the same value, because `clan.core.settings.directory` is
`builtins.toString self` (clan-core,
`modules/clan/top-level-interface.nix:116`). Thus the tested path is in
the store copy of the flake, which for a git flake holds only tracked
files. `clan vars generate` is not complete until the result is at least
staged, thus the procedure of §15.10 commits the result. The message of
the `throw` says so.

Every host that must verify the signatures of a signing policy lists its
public keys, by state (§7.9):

- each **target**, in the accepted-key table of its deploy agent: the
  **live** versions of the policies that cover it, from the ownership
  table of §15.2 (`acceptedKeysOf`). Step 4 of §12.4 reads that table;
- **every deployable machine**, also a receiver, in
  `nix.settings.trusted-public-keys` and in the `integrityKeys` of the
  agent: the integrity set, which is every **live and retired** version
  of every signed policy (`integrityTrustedPublicKeys`) and the key of
  `cache.nixos.org`. It is one set for the fleet, because a path that
  the fleet built has the signature of the policy that first copied it
  to a receiver, and every policy signature attests the same bytes of
  the build host (§12.4 step 5). A receiver needs the set to accept a
  copy, because the destination store enforces `require-sigs` against
  its own key list (§10.1). A target needs the set to substitute a
  closure and to pass the closure check.

A **revoked** version is in neither.

## 7.9 Key versions, and rotation

`<v>` increases only when a signing policy gets a new keypair. The key
name is part of the signature, and nix verifies a signature only against
the public key of that name, in `verifyDetached`
(`src/libutil/signature/local-keys.cc:167-174`). Thus the version
describes itself, and two versions never collide, if a version is never
generated again in place (§7.8).

Invariants: I-9, K-3 (§18).

The versions of a signing policy, and the state of each, are fleet data.
They are in `policyKeyVersions` of `library/nix/ci/ownership.nix`
(§15.2), and not in the configuration of the signer. A policy that is
not in `policyKeyVersions` has `defaultKeyVersions`: version 1, `live`.
The `secretKeyPaths` of the signer, the `keyNames` of the master and the
tables of every target all come from that one list, oldest first. Thus
they cannot disagree about the versions. A value per host would let a
target accept `1` while the signer signs with `2`, which fails every
deployment of that signing policy with no clear cause.

| State | The signer signs with it | It binds the policy on a target (§12.4 step 4) | It verifies the integrity of a closure, and is in `trusted-public-keys` |
|---|---|---|---|
| `live` | yes | yes | yes |
| `retired` | no | no | yes |
| `revoked` | no | no | no |

A signed policy with no live version fails an assertion when a machine
is evaluated (`policiesWithNoLiveKey`, in
`library/nix/nixosModules/ci/ownership-assertions.nix`), because nothing
could be signed under it and nothing that it covers could be deployed.
The same module refuses a repeated version and an unknown state
(`malformedKeyVersions`), and warns about an entry for a policy that no
machine accepts.

A rotation needs no flag day, because the signatures of a path are a
set: each `nix store sign` adds one, and `LocalStore::addSignatures`
(`src/libstore/local-store.cc:1642-1657`) keeps the signatures that the
path already has. Thus a closure can have the two:

1. add version `v+1` as `live` after `v`, run `clan vars generate`,
   commit (§15.10), and deploy. When the signer host has activated the
   change, the signer signs with the two versions, and every target that
   has activated it accepts the two;
2. when every target that accepts the policy has activated step 1, set
   `v` to `retired`, commit, and deploy. The signer signs with `v+1`
   only, and the private half of `v` leaves the signer host (§7.8).

Step 2 must wait until step 1 is on every target, and a command checks
this: `clan-destiny-buildbot-master check-agents --settings <file>`, on
the master host, pings the agent of every built machine with the deploy
key of the master. It prints one line per machine, and lists each
machine that did not answer or whose reply does not have a live key of a
policy that covers it. It exits 1 if there is such a machine (§12.10).
Bring a listed target forward with `clan machines update` before step 2.
A target that missed step 1 would refuse every closure that is signed
after step 2, also the closure that would update it. A retired version
continues to verify the integrity of the paths that it signed, thus a
rotation does not orphan the content of a cache or of a target. But a
retired version does not bind the policy: the deploy agent does not
activate a closure that has only the signature of `v`.

Thus a closure with two keys of one signing policy is normal, and the
deploy agent reports the two (§12.3). §20.7 is the procedure for the
operator.

## 7.10 Revocation

Invariants: K-3 (§18).

A revocation is a change to the ownership table and a deployment, in
this order. §20.8 is the procedure for the operator:

1. remove the push access of the person in gitolite. This stops new
   content on the references of the policy, and it has an effect
   immediately;
2. set the version to `revoked` in `policyKeyVersions` (§15.2), commit,
   and deploy. Each machine that activates the change trusts that key
   for nothing: the key leaves the policy-key table, the integrity set
   and `trusted-public-keys`. On the signer host, the generator of the
   version is not declared, thus its private half is removed at the
   activation of that host, and the signer does not sign with it after
   that;
3. purge the paths that only that key vouched for, with the procedure of
   §12.10.

Deploy the signer host first, because its activation stops new
signatures. `clan machines update <signer host>` does this without a
pipeline. Until a machine has activated step 2, it continues to accept
closures that the revoked key signed. An attacker also needs the deploy
trigger of the master to use that (§16.10).

A policy continues to sign through a revocation only if it has a second
live version. A revocation of the one live version of a policy leaves it
with none, which the assertion of §7.9 refuses. Thus the same commit
adds `v+1` as `live`, or removes the policy from the accepted list of
every machine. For the `admin` policy, only the first is possible. When
the key is not known to be compromised, the revocation uses the pipeline
as a rotation (§7.9) whose step 2 sets `v` to `revoked` and not to
`retired`. When the key is compromised, nothing that `v` signed can be
trusted while `v+1` goes to the fleet, and a target that does not know
`v+1` refuses a closure with only that signature. Thus a compromised
`admin` key is replaced with `clan machines update`, which is the path
of the administrator for all changes that the pipeline cannot carry.

## 7.11 What the signer is, and is not, for

The signer exists because a closure is **activated** on a machine. All
its terms follow from that: a reference maps to a signing policy, a
signing policy maps to a set of machines, and a signature is the data
that a machine can check before it runs code from a store path.

A repository whose outputs are only built, and never activated, needs
none of this. This section and §12 are not among the parts that such a
codebase uses again. Thus such a codebase adds no mode here: it never
asks a signer for a signature.

Such a codebase needs a change to §8. The evaluator runs the vars gate
of §11 after every evaluation and imports it, and the subject of the
gate is the secrets of a clan machine. Thus the evaluator is specific to
a clan: a second codebase must make the gate optional before it uses the
evaluator. §13.10 lists the parts that a second codebase uses without a
change: the form of the evaluation step, the record models, the build
step and the cache mechanisms.
