# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Steps that report the vars verdict, find the deploy inputs, probe a
target and deploy to it.

The steps do not use `clan machines update`. That command runs the vars
generators, which need a key and can commit to the repository. Its
library function builds on the target.
"""

import re
from collections.abc import Generator
from typing import Any

from buildbot import interfaces
from buildbot.data import resultspec
from buildbot.process import buildstep, results
from clan_destiny.deploy_agent import protocol as deploy_protocol
from twisted.internet import defer

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    settings,
    tables,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GATE_ERROR as PROPERTY_CLAN_GATE_ERROR,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GATE_OK as PROPERTY_CLAN_GATE_OK,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GATE_REPORT as PROPERTY_CLAN_GATE_REPORT,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GENERATION as PROPERTY_CLAN_GENERATION,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_LABEL as PROPERTY_CLAN_LABEL,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_ONLINE as PROPERTY_CLAN_ONLINE,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_SOURCE_BUILD as PROPERTY_CLAN_SOURCE_BUILD,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_COMMIT as PROPERTY_NIX_COMMIT,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_OUT_PATH as PROPERTY_NIX_OUT_PATH,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SIGNED_BY as PROPERTY_NIX_SIGNED_BY,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils


class VarsVerdict(buildstep.BuildStep):
    """Report the vars verdict that the evaluation gave for this machine.

    Stale vars give WARNINGS: the build continues, and the deploy step
    skips. A missing verdict, or a gate that did not run, gives FAILURE
    and halts the build before the deploy trigger. Without this halt,
    the deployment would skip its activation and report success.
    """

    name = "clan-vars-gate"
    haltOnFailure = True
    # The verdict is about the evaluated tree, not the closure. Thus the
    # step also reports it after an earlier step failed.
    alwaysRun = True
    description = "checking vars"
    descriptionDone = "vars current"

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        error = self.getProperty(PROPERTY_CLAN_GATE_ERROR)
        if error is not None or not self.hasProperty(PROPERTY_CLAN_GATE_OK):
            reason = (
                f"the vars gate did not run for this evaluation: {error}"
                if error is not None
                else "this build carries no vars verdict"
            )
            # buildbot discards the message of a `BuildStepFailed`. This
            # step has no command log, so it writes the reason to a log.
            yield self.addCompleteLog("gate", reason)
            self.descriptionDone = "vars gate did not run"
            raise buildstep.BuildStepFailed(reason)
        problems = list(self.getProperty(PROPERTY_CLAN_GATE_REPORT) or [])
        if problems or not self.getProperty(PROPERTY_CLAN_GATE_OK):
            yield self.addCompleteLog("gate", "\n".join(problems))
            self.descriptionDone = f"{len(problems)} vars problem(s)"
            return results.WARNINGS
        return results.SUCCESS


class _Candidate:
    """A pipeline build of one machine on one reference.

    `signed` is True if the sign step ran. Then the copy and the root
    registration also ran.
    """

    def __init__(
        self, build: dict[str, Any], properties: dict[str, tuple[Any, str]]
    ) -> None:
        self.number: int = int(build["number"])
        self.properties = properties
        toplevel = _property(properties, PROPERTY_NIX_OUT_PATH)
        self.toplevel: str = toplevel if isinstance(toplevel, str) else ""
        self.signed = PROPERTY_NIX_SIGNED_BY in properties


#: The maximum number of recent finished pipeline builds that the lookup
#: reads, of all references.
_SCAN = 50

#: The results of a pipeline build whose closure can be deployed. WARNINGS
#: is a build with stale vars, and the deploy step skips its closure.
_USABLE = (results.SUCCESS, results.WARNINGS)


class _Lookup:
    """The result of `_newest_candidate`.

    `passed_over` holds the number and the result of each finished build
    of the reference that is newer than `candidate` and did not succeed.
    """

    def __init__(
        self,
        candidate: _Candidate | None,
        passed_over: list[tuple[int, int]],
    ) -> None:
        self.candidate = candidate
        self.passed_over = passed_over

    def describe_passed_over(self) -> str:
        """Return the builds in `passed_over`, as `#<number> (<result>)`."""
        return ", ".join(
            f"#{number} ({results.Results[result]})"
            for number, result in self.passed_over
        )


@defer.inlineCallbacks
def _newest_candidate(
    master: Any, pipeline_builder: str, branch: str
) -> Generator[defer.Deferred[Any], Any, _Lookup]:
    """Find the newest pipeline build of `branch` that can be deployed.

    The function reads the last `_SCAN` finished builds of
    `pipeline_builder`, newest first. The candidate is the first build
    of `branch` that ended with SUCCESS or WARNINGS and has a closure.
    The function does not stop at a newer build of `branch` that ended
    with another result. It records that build in `passed_over`.

    The candidate is None if no build of the scan matches.
    """
    builds = yield master.data.get(
        ("builders", pipeline_builder, "builds"),
        filters=[resultspec.Filter("complete", "eq", [True])],
        order=["-number"],
        limit=_SCAN,
    )
    passed_over: list[tuple[int, int]] = []
    for build in builds:
        properties = yield master.data.get(
            ("builds", build["buildid"], "properties")
        )
        if _property(properties, "branch") != branch:
            continue
        if build["results"] not in _USABLE:
            passed_over.append((int(build["number"]), int(build["results"])))
            continue
        candidate = _Candidate(build, properties)
        if not candidate.toplevel:
            continue
        return _Lookup(candidate, passed_over)
    return _Lookup(None, passed_over)


class ResolveDeployInputs(buildstep.BuildStep):
    """Find the closure and the vars verdict for a forced deployment.

    A triggered deployment gets these properties from the pipeline. A
    forced deployment does not, and without them the deploy step skips
    and reports success.

    The step copies the closure and the vars verdict of the newest
    pipeline build of this machine and reference that ended with SUCCESS
    or WARNINGS. The verdict depends only on the commit and the machine,
    so the step can reuse it. The receiver keeps only a few closures of
    each machine, so the agent can fail to get an old closure from the
    zone cache.

    A newer build of the reference that did not succeed has no closure
    in the zone cache. The step uses the older build, gives WARNINGS,
    and names the newer builds in its `passed-over` log.

    The agent on the target verifies the signature, so this step is not
    a security check.

    The step fails if no build matches, or if the build that it finds is
    not signed. It does not try an older build in that case.
    """

    name = "clan-deploy-inputs"
    haltOnFailure = True
    description = "resolving"
    descriptionDone = "resolved"
    renderables = ("machine", "pipeline_builder")

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        pipeline_builder: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.pipeline_builder = steps_utils.rendered(pipeline_builder)
        super().__init__(**kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        assert self.master is not None
        branch = self.getProperty("branch")
        lookup: _Lookup = yield _newest_candidate(
            self.master, self.pipeline_builder, branch
        )
        if lookup.passed_over:
            yield self.addCompleteLog(
                "passed-over",
                f"these {self.pipeline_builder} builds of {branch!r} did "
                "not succeed, so their closures are not deployed: "
                f"{lookup.describe_passed_over()}",
            )
        candidate = lookup.candidate
        if candidate is None:
            # buildbot discards the message of a `BuildStepFailed`
            # (`buildbot/process/buildstep.py:578-579`). This step has no
            # command log, so it writes the reason to a log.
            reason = (
                f"no {self.pipeline_builder} build of {branch!r} succeeded "
                f"with a closure for {self.machine}, in the last {_SCAN} "
                "finished builds; force the evaluation of that "
                "reference first, which builds the closure, signs it and "
                "copies it to this machine's cache"
            )
            yield self.addCompleteLog("resolve", reason)
            self.descriptionDone = "nothing to deploy"
            raise buildstep.BuildStepFailed(reason)
        if not candidate.signed:
            # Do not try an older build. An older signed build exists only
            # if the policy table changed, and then the current policy
            # does not authorise its closure.
            reason = _unsigned_reason(
                builder=self.pipeline_builder,
                machine=self.machine,
                ref=branch,
            )
            yield self.addCompleteLog("resolve", reason)
            self.descriptionDone = "outside the signing policy"
            raise buildstep.BuildStepFailed(reason)
        adopted = self._adopt(candidate)
        if not lookup.passed_over:
            return adopted
        self.descriptionDone += (
            f", newer failed: {lookup.describe_passed_over()}"
        )
        return results.worst_status(adopted, results.WARNINGS)

    def _adopt(self, candidate: _Candidate) -> int:
        properties = candidate.properties
        gate_ok = bool(_property(properties, PROPERTY_CLAN_GATE_OK))
        report = list(_property(properties, PROPERTY_CLAN_GATE_REPORT) or [])
        self.setProperty(PROPERTY_NIX_OUT_PATH, candidate.toplevel, self.name)
        self.setProperty(PROPERTY_CLAN_GATE_OK, gate_ok, self.name)
        self.setProperty(PROPERTY_CLAN_GATE_REPORT, report, self.name)
        self.setProperty(
            PROPERTY_CLAN_SOURCE_BUILD, candidate.number, self.name
        )
        commit = _property(properties, PROPERTY_NIX_COMMIT)
        if isinstance(commit, str):
            self.setProperty(PROPERTY_NIX_COMMIT, commit, self.name)
        generation = _property(
            properties, PROPERTY_MASTER_EVALUATING_GENERATION
        )
        if generation is not None:
            self.setProperty(
                PROPERTY_MASTER_EVALUATING_GENERATION, generation, self.name
            )
        origin = f"{self.pipeline_builder} #{candidate.number}"
        if gate_ok:
            self.descriptionDone = f"from {origin}"
            return results.SUCCESS
        self.descriptionDone = f"from {origin}, {len(report)} vars problem(s)"
        return results.WARNINGS


def _property(properties: dict[str, tuple[Any, str]], name: str) -> Any:
    """Return one value from the `{name: (value, source)}` dict of the
    data API, or None."""
    entry = properties.get(name)
    return entry[0] if entry is not None else None


def _unsigned_reason(*, builder: str, machine: str, ref: str) -> str:
    """Return the log text for an unsigned closure, with the remedy."""
    policy = tables.SigningPolicies.select(ref)
    if policy is None:
        scope = "that reference belongs to no signing policy"
    else:
        scope = (
            f"that reference belongs to the signing policy {policy.name}, "
            f"which did not cover {machine} when that build ran"
        )
    return (
        f"the newest {builder} build of {ref!r} holds a closure for "
        f"{machine} that was never signed: {scope}, so that closure was "
        "not copied to this machine's zone cache and has no garbage "
        "collection root, and the agent on the target would refuse it; "
        f"deploy from a reference whose signing policy covers {machine}, "
        "or ask an administrator to deploy from the shared branch "
        f"{constants.SHARED_BRANCH!r}"
    )


#: The ssh errors when the name did not resolve or the TCP connection
#: failed. Only these errors mean that the target is offline.
#:
#: ssh also exits with 255 when it reached sshd. Do not add an error of
#: that kind here, for example "Connection closed by <address>",
#: "Connection reset by <address>" or a timeout during the banner
#: exchange. ssh prints such an error when sshd drops a connection after
#: the TCP connect, for example because of `MaxStartups` or
#: `PerSourcePenalties`. OpenSSH 10.5p1 enables `PerSourcePenalties` by
#: default. Each refused authentication adds 5 seconds of penalty to the
#: source address. At 15 seconds, sshd drops all the connections from
#: that address, for up to 10 minutes. Thus a refused key gives a refused
#: key error first, and then dropped connections. Both are FAILURE.
_UNREACHABLE = re.compile(
    r"^ssh: (?:connect to host \S+ port \S+: "
    r"(?:Connection timed out|Connection refused|No route to host"
    r"|Network is unreachable|Host is down)"
    r"|Could not resolve hostname )",
    re.MULTILINE,
)


class DeployProbe(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Ask the agent on the target if the target is reachable.

    The step gives SKIPPED only when ssh did not reach the target. Every
    other error gives FAILURE: for example a refused key, a changed host
    key, or an agent that answers for another machine.

    buildbot keeps a build request queued for ever when the only worker
    of its builder is absent. Thus the deploy builders run on the
    master-local worker, and this step decides if the target is offline.

    `maxTime` limits the probe. It is longer than the ssh connect
    timeout, so an offline target gives the error of ssh.
    """

    name = "clan-deploy-probe"
    description = "probing"
    descriptionDone = "reachable"
    # The master host does not suspend.
    sleep_lock = False
    renderables = ("machine", "target", "identity", "known_hosts")

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        target: interfaces.IMaybeRenderableType[str],
        identity: interfaces.IMaybeRenderableType[str],
        known_hosts: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.target = steps_utils.rendered(target)
        self.identity = steps_utils.rendered(identity)
        self.known_hosts = steps_utils.rendered(known_hosts)
        if "maxTime" not in kwargs:
            kwargs["maxTime"] = settings.current().deploy.probe_max_time_sec
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        cmd = yield self.makeRemoteShellCommand(
            command=steps_utils.ssh_command(
                self.target,
                identity=self.identity,
                known_hosts=self.known_hosts,
            ),
            initialStdin=deploy_protocol.PingRequest().to_line() + "\n",
            collectStdout=True,
            collectStderr=True,
        )
        yield self.runCommand(cmd)
        if cmd.rc == 255 and _UNREACHABLE.search(cmd.stderr):
            self.setProperty(PROPERTY_CLAN_ONLINE, False, self.name)
            self.descriptionDone = "offline, skipped"
            return results.SKIPPED
        self.setProperty(PROPERTY_CLAN_ONLINE, False, self.name)
        if cmd.didFail():
            self.descriptionDone = "refused"
            return results.FAILURE
        try:
            result = deploy_protocol.find_result(cmd.stdout)
        except deploy_protocol.DecodeError as ex:
            yield self.addCompleteLog("agent", cmd.stdout)
            raise buildstep.BuildStepFailed(
                f"the deploy agent on {self.target} did not answer the "
                f"probe: {ex}"
            ) from ex
        yield self.addCompleteLog("agent", result.to_line())
        if not isinstance(result, deploy_protocol.PingResult):
            raise buildstep.BuildStepFailed(
                f"the deploy agent answered {result.op} to a probe"
            )
        if result.machine != self.machine:
            raise buildstep.BuildStepFailed(
                f"{self.target} answered as {result.machine!r}, not as "
                f"{self.machine!r}"
            )
        self.setProperty(PROPERTY_CLAN_ONLINE, True, self.name)
        return results.SUCCESS


class Deploy(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Send one closure to the agent on the target, which activates it.

    The agent finds its own name, its keys and the signing policy. It
    refuses a request with other fields.

    Deployments of one machine run one at a time, but not always in the
    order of their closures. Thus the step skips when a newer pipeline
    build of the same machine and reference ended with SUCCESS or
    WARNINGS and has another closure, or an unsigned one. That newer
    build triggers its own deployment. A newer build that did not
    succeed does not replace this deployment.

    `maxTime` limits the full request. The silence timeout stays,
    because the agent streams its output.

    Args:
        action: `switch` by default. The agent also accepts `boot`, but
            the pipeline does not use it.
    """

    name = "clan-deploy"
    description = "deploying"
    descriptionDone = "deployed"
    # The master host does not suspend.
    sleep_lock = False
    renderables = (
        "machine",
        "target",
        "toplevel",
        "pipeline_builder",
        "action",
        "identity",
        "known_hosts",
    )

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        target: interfaces.IMaybeRenderableType[str],
        toplevel: interfaces.IMaybeRenderableType[str],
        pipeline_builder: interfaces.IMaybeRenderableType[str],
        identity: interfaces.IMaybeRenderableType[str],
        known_hosts: interfaces.IMaybeRenderableType[str],
        action: interfaces.IMaybeRenderableType[str] = "switch",
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.target = steps_utils.rendered(target)
        self.toplevel = steps_utils.rendered(toplevel)
        self.pipeline_builder = steps_utils.rendered(pipeline_builder)
        self.identity = steps_utils.rendered(identity)
        self.known_hosts = steps_utils.rendered(known_hosts)
        self.action = steps_utils.rendered(action)
        if "maxTime" not in kwargs:
            kwargs["maxTime"] = settings.current().deploy.activate_max_time_sec
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        assert self.build is not None
        try:
            action = deploy_protocol.Action(self.action)
        except ValueError:
            raise buildstep.BuildStepFailed(
                f"{self.action!r} is not an action the deploy agent "
                "implements; the deploy builder must render one of "
                + ", ".join(
                    repr(member.value) for member in deploy_protocol.Action
                )
            ) from None
        superseded = yield self._superseded_by()
        if superseded is not None:
            yield self.addCompleteLog(
                "superseded",
                f"{self.pipeline_builder} #{superseded} completed after "
                f"the build this deployment came from, with another "
                f"closure for {self.machine} or none that may be deployed; "
                "that build's own deployment applies it",
            )
            self.descriptionDone = f"superseded by #{superseded}"
            return results.SKIPPED
        # The request model of the agent makes an invalid field fail
        # before the ssh connection. The agent validates it again.
        request = deploy_protocol.DeployRequest(
            toplevel=self.toplevel,
            action=action,
            request_id=f"buildbot/{self.build.number}/{self.name}",
        )
        cmd = yield self.makeRemoteShellCommand(
            command=steps_utils.ssh_command(
                self.target,
                identity=self.identity,
                known_hosts=self.known_hosts,
            ),
            initialStdin=request.to_line() + "\n",
            collectStdout=True,
        )
        yield self.runCommand(cmd)
        if cmd.didFail():
            return results.FAILURE
        try:
            result = deploy_protocol.find_result(cmd.stdout)
        except deploy_protocol.DecodeError as ex:
            yield self.addCompleteLog("agent", cmd.stdout)
            raise buildstep.BuildStepFailed(
                f"the deploy agent did not confirm the activation: {ex}"
            ) from ex
        if not isinstance(result, deploy_protocol.DeployResult):
            yield self.addCompleteLog("agent", result.to_line())
            raise buildstep.BuildStepFailed(
                f"the deploy agent answered {result.op}, and only "
                f"{deploy_protocol.Operation.DEPLOY} activates a closure"
            )
        # Log the parsed result, so a field that the orchestrator
        # ignored does not show.
        yield self.addCompleteLog("agent", result.to_line())
        self.setProperty(PROPERTY_CLAN_GENERATION, result.generation, self.name)
        self.setProperty(PROPERTY_CLAN_LABEL, result.label, self.name)
        self.descriptionDone = (
            f"generation {result.generation} ({result.label}) "
            f"by {result.signer}"
        )
        return results.SUCCESS

    @defer.inlineCallbacks
    def _superseded_by(
        self,
    ) -> Generator[defer.Deferred[Any], Any, int | None]:
        """Return the number of a newer pipeline build that replaces this
        deployment, or None.

        Only a build that ended with SUCCESS or WARNINGS can replace the
        deployment. A build that is still running cannot.

        Raises:
            BuildStepFailed: The build does not tell which pipeline build
                it came from.
        """
        assert self.master is not None
        source = self.getProperty(PROPERTY_CLAN_SOURCE_BUILD)
        if not isinstance(source, int):
            raise buildstep.BuildStepFailed(
                "this deployment does not say which pipeline build it "
                f"came from ({PROPERTY_CLAN_SOURCE_BUILD} is not set), so "
                "it cannot tell whether a newer one replaced it"
            )
        lookup: _Lookup = yield _newest_candidate(
            self.master, self.pipeline_builder, self.getProperty("branch")
        )
        candidate = lookup.candidate
        if candidate is None or candidate.number <= source:
            return None
        if candidate.signed and candidate.toplevel == self.toplevel:
            return None
        return candidate.number
