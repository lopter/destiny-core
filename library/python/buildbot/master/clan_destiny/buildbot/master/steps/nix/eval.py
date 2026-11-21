# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Steps that evaluate the machines and show the evaluation errors.

`EvalJobs` triggers the pipeline of each machine. `EvalFailed` shows one
evaluation error as a failed build.
"""

from collections.abc import Generator, Sequence
from typing import Any, cast

import twisted.python.failure
from buildbot import interfaces
from buildbot.process import buildstep, logobserver, properties, results
from clan_destiny.buildbot.common import wire
from clan_destiny.buildbot.common.protocol import (
    evaluator as evaluator_protocol,
)
from twisted.internet import defer
from twisted.python import log

from clan_destiny.buildbot.master import settings as master_settings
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
    PROPERTY_MACHINE as PROPERTY_CLAN_MACHINE,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_ATTR as PROPERTY_NIX_ATTR,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_COMMIT as PROPERTY_NIX_COMMIT,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_DRV_PATH as PROPERTY_NIX_DRV_PATH,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_ERROR as PROPERTY_NIX_ERROR,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_OUT_PATH as PROPERTY_NIX_OUT_PATH,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SOURCE_PATH as PROPERTY_NIX_SOURCE_PATH,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils


class EvalJobs(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Ask the evaluator for the machines, and trigger the pipeline of each.

    The step runs `clan-destiny-eval-jobs` on the worker, and a log
    observer reads each JSON record as it arrives. `BuildStep.run` runs
    in the master process, where the socket of the evaluator does not
    exist. The evaluator resolves `ref` to the commit, not the master.

    The step does not wait for the triggered builds. It waits until each
    buildset exists, and fails if a buildset cannot be created.

    A machine of `machines` that the commit does not have is a warning,
    with an `absent` log. A machine of the commit that is not in
    `known_machines` is a warning, with an `unknown` log, and has no
    build. In the two cases, the machine list of this master is older
    than the commit.

    The evaluator stops nix-eval-jobs when its own deadline expires, because
    nix-eval-jobs has no timeout option. Make `client_timeout_sec` longer
    than that deadline, and `maxTime` longer than `client_timeout_sec`.
    Then the first deadline to expire gives the reason.

    Args:
        ref: The git reference to evaluate.
        machines: The machines to evaluate.
        known_machines: All the machines that this master knows, also
            those that it does not evaluate.
        socket_path: The socket of the evaluator, on the worker.
        failed_scheduler: The scheduler of the `EvalFailed` builder.
        trigger_prefix: The prefix of the scheduler name of each machine.
        codebase: The codebase of the triggered sourcestamps.
        client_timeout_sec: The deadline of the command for the full
            answer.
    """

    name = "nix-eval-jobs"
    description = "evaluating"
    descriptionDone = "evaluated"
    renderables = ("ref", "socket_path")

    def __init__(
        self,
        ref: interfaces.IMaybeRenderableType[str],
        machines: Sequence[str],
        known_machines: Sequence[str],
        socket_path: interfaces.IMaybeRenderableType[str],
        failed_scheduler: str,
        trigger_prefix: str,
        codebase: str,
        client_timeout_sec: int,
        **kwargs: Any,
    ) -> None:
        self.ref = steps_utils.rendered(ref)
        self.client_timeout_sec = client_timeout_sec
        self.machines = machines
        self.known_machines = known_machines
        self.socket_path = steps_utils.rendered(socket_path)
        self.failed_scheduler = failed_scheduler
        self.trigger_prefix = trigger_prefix
        self.codebase = codebase
        # The command writes nothing until the first record. That can take
        # longer than the default silence timeout of buildbot (20 minutes).
        kwargs.setdefault("timeout", None)
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

        self._commit = ""
        self._source = ""
        self._generation = ""
        self._triggered: set[str] = set()
        self._scheduling: list[defer.Deferred[Any]] = []
        self._unscheduled: list[str] = []
        self._jobs: list[evaluator_protocol.JobRecord] = []
        self._errors: list[evaluator_protocol.JobError] = []
        self._absent: list[str] = []
        self._unknown: list[str] = []
        self._unreadable: list[str] = []
        self._fatal = False
        self._done = False
        self._shared_vars_problems: tuple[str, ...] = ()
        observer = logobserver.LineConsumerLogObserver(self._consume)
        # The observer has its own line limit, and drops a longer line
        # without an error. A dropped record is a machine without a trigger.
        observer.setMaxLineLength(wire.MAX_RESPONSE_BYTES)
        # The observer declares `ILogObserver` with the zope `@implementer`
        # decorator, which the type checker does not see.
        self.addLogObserver("stdio", cast(interfaces.ILogObserver, observer))

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        self._generation = master_settings.running_generation()
        self.setProperty(
            PROPERTY_MASTER_EVALUATING_GENERATION, self._generation, self.name
        )
        cmd = yield self.makeRemoteShellCommand(
            command=[
                "clan-destiny-eval-jobs",
                "--socket",
                self.socket_path,
                "--ref",
                self.ref,
                "--timeout",
                str(self.client_timeout_sec),
                *_machine_arguments(self.machines),
            ]
        )
        yield self.runCommand(cmd)
        # Wait until each requested buildset exists or its creation fails.
        yield defer.gatherResults(self._scheduling)

        self.setProperty(PROPERTY_NIX_COMMIT, self._commit, self.name)
        self.setProperty(PROPERTY_NIX_SOURCE_PATH, self._source, self.name)
        yield self._report()
        self.descriptionDone = (
            f"{len(self._triggered - set(self._unscheduled))} machine(s) "
            f"triggered, {len(self._errors)} eval error(s)"
        )
        if self._absent:
            self.descriptionDone += f", {len(self._absent)} absent machine(s)"
        if self._unknown:
            self.descriptionDone += f", {len(self._unknown)} unknown machine(s)"

        if self._unscheduled:
            yield self.addCompleteLog(
                "unscheduled", "\n".join(self._unscheduled)
            )
            raise buildstep.BuildStepFailed(
                f"{len(self._unscheduled)} build(s) could not be "
                "scheduled, so their machines are absent from this run: "
                + ", ".join(self._unscheduled)
            )
        if self._unreadable:
            yield self.addCompleteLog("unreadable", "\n".join(self._unreadable))
            raise buildstep.BuildStepFailed(
                "the evaluation wrote lines this orchestrator cannot read, "
                "so the record list it reports is not the one it produced"
            )
        if self._fatal:
            raise buildstep.BuildStepFailed(
                "the evaluation hit a fatal error and was aborted; no job "
                "list from it is trustworthy"
            )
        if cmd.didFail():
            # The evaluator refused the run. This applies also to the
            # records that arrived before.
            raise buildstep.BuildStepFailed(
                "the evaluation did not finish; see the step log"
            )
        if not self._done:
            raise buildstep.BuildStepFailed(
                "the evaluation ended without reporting that its record "
                "list was complete"
            )
        unanswered = self._unanswered()
        if unanswered:
            yield self.addCompleteLog("unanswered", "\n".join(unanswered))
            raise buildstep.BuildStepFailed(
                f"the evaluation reported neither a record nor an error "
                f"for {len(unanswered)} machine(s) it was asked about, so "
                "those machines would be silently absent from this run"
            )
        if self._shared_vars_problems:
            # Only a warning: the vars verdict of each machine already
            # contains these problems.
            yield self.addCompleteLog(
                "vars", "\n".join(self._shared_vars_problems)
            )
        if self._absent:
            yield self.addCompleteLog("absent", self._absent_report())
        if self._unknown:
            yield self.addCompleteLog("unknown", self._unknown_report())
        if (
            self._errors
            or self._shared_vars_problems
            or self._absent
            or self._unknown
        ):
            return results.WARNINGS
        return results.SUCCESS

    def _unanswered(self) -> list[str]:
        """Find the requested machines that have no record and no error.

        Without this check, a machine that the evaluation dropped has no
        build and no error, and the run succeeds. An error matches a
        machine when its attribute is the machine name.

        Returns:
            The sorted names of the machines.
        """
        answered = self._triggered | {error.attr for error in self._errors}
        return sorted(set(self.machines) - answered - set(self._absent))

    def _absent_report(self) -> str:
        machines = "\n".join(sorted(self._absent))
        return (
            "The evaluated commit does not have these machines, which this "
            "master asked for:\n"
            f"{machines}\n"
            f"{_OLD_MACHINE_LIST}"
        )

    def _unknown_report(self) -> str:
        machines = "\n".join(self._unknown)
        return (
            "The evaluated commit has these machines, which this master "
            "does not know. They were not evaluated and have no build:\n"
            f"{machines}\n"
            f"{_OLD_MACHINE_LIST}"
        )

    def _consume(self) -> Generator[None, tuple[str, str], None]:
        """Read the standard output of the command, one line at a time.

        The line observer sends the lines to this generator on the reactor
        thread. `scheduler.trigger` must be called from that thread.
        """
        while True:
            stream, line = yield
            if stream != "o":
                continue
            self._on_line(line)

    def _on_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            message = evaluator_protocol.decode_response(text.encode())
        except wire.DecodeError as ex:
            # Do not raise here: the exception would go into the delivery
            # of the log chunk. `run` fails the step after the command.
            self._unreadable.append(f"{text[:200]}: {ex}")
            return
        match message:
            case evaluator_protocol.JobRecord():
                self._commit = message.commit
                self._source = message.source_path
                self._jobs.append(message)
                if not self._has_scheduler(message.machine):
                    # This master does not build this machine, thus it
                    # did not ask for it.
                    self._unreadable.append(
                        f"{message.machine} has no pipeline on this "
                        "master, so the evaluation reported a machine "
                        "it was not asked about"
                    )
                    return
                if message.machine in self._triggered:
                    self._unreadable.append(
                        f"{message.machine} was reported twice, so the "
                        "record list is not one evaluation's"
                    )
                    return
                self._triggered.add(message.machine)
                self._trigger(message)
            case evaluator_protocol.JobError():
                self._commit = message.commit
                self._source = message.source_path
                if message.absent:
                    self._absent.append(message.attr)
                    return
                self._errors.append(message)
                if message.fatal:
                    # The evaluator stopped the run. Do not show it as the
                    # failure of one attribute.
                    self._fatal = True
                    return
                self._render_failure(message)
            case evaluator_protocol.EvaluateDone():
                self._commit = message.commit
                self._source = message.source_path
                self._shared_vars_problems = message.shared_vars_problems
                self._unknown = sorted(
                    set(message.unrequested_machines) - set(self.known_machines)
                )
                self._done = True
            case _:
                # The command writes a `failure` on its standard error and
                # exits with a non-zero status, thus it does not come here.
                self._unreadable.append(f"unexpected message: {text[:200]}")

    def _has_scheduler(self, machine: str) -> bool:
        assert self.master is not None
        return (
            f"{self.trigger_prefix}{machine}"
            in self.master.scheduler_manager.namedServices
        )

    def _render_failure(self, error: evaluator_protocol.JobError) -> None:
        """Trigger an `EvalFailed` build for the error of one attribute."""
        props = properties.Properties()
        props.setProperty(PROPERTY_NIX_ATTR, error.attr, self.name)
        props.setProperty(PROPERTY_NIX_ERROR, error.error, self.name)
        props.setProperty(PROPERTY_NIX_COMMIT, error.commit, self.name)
        self._schedule(self.failed_scheduler, error.attr, error.commit, props)

    def _trigger(self, job: evaluator_protocol.JobRecord) -> None:
        """Trigger the pipeline of one machine."""
        props = properties.Properties()
        props.setProperty(PROPERTY_CLAN_MACHINE, job.machine, self.name)
        props.setProperty(PROPERTY_NIX_DRV_PATH, job.drv_path, self.name)
        props.setProperty(PROPERTY_NIX_OUT_PATH, job.out_path, self.name)
        props.setProperty(PROPERTY_NIX_COMMIT, job.commit, self.name)
        props.setProperty(PROPERTY_CLAN_GATE_OK, job.vars.ok, self.name)
        props.setProperty(
            PROPERTY_CLAN_GATE_REPORT, list(job.vars.problems), self.name
        )
        props.setProperty(PROPERTY_CLAN_GATE_ERROR, job.vars.error, self.name)
        props.setProperty(
            PROPERTY_MASTER_EVALUATING_GENERATION, self._generation, self.name
        )
        self._schedule(
            f"{self.trigger_prefix}{job.machine}",
            job.machine,
            job.commit,
            props,
        )

    def _schedule(
        self,
        scheduler_name: str,
        label: str,
        commit: str,
        props: properties.Properties,
    ) -> None:
        """Ask a `Triggerable` scheduler for one buildset.

        `Triggerable.trigger` returns two deferreds. The first fails when
        the buildset cannot be created, and `run` waits for it. The second
        fails when the scheduler stops before the build ends, thus it gets
        an errback that ignores the failure.

        Args:
            scheduler_name: The name of the scheduler.
            label: The name of the build in the log and in the step result.
            commit: The revision of the sourcestamp.
            props: The properties of the buildset.
        """
        assert self.master is not None
        assert self.build is not None
        scheduler = self.master.scheduler_manager.namedServices[scheduler_name]
        ids_deferred: defer.Deferred[Any]
        result_deferred: defer.Deferred[Any]
        ids_deferred, result_deferred = scheduler.trigger(
            waited_for=False,
            sourcestamps=[self._sourcestamp(commit)],
            set_props=props,
            parent_buildid=self.build.buildid,
            parent_relationship="Triggered from",
        )
        result_deferred.addErrback(lambda _: None)

        def unscheduled(reason: twisted.python.failure.Failure) -> None:
            log.err(reason, f"the build for {label} could not be scheduled")
            self._unscheduled.append(label)

        self._scheduling.append(
            ids_deferred.addCallbacks(lambda _: None, unscheduled)
        )

    def _sourcestamp(self, commit: str) -> dict[str, str]:
        """Make the sourcestamp of a triggered build.

        The revision is the commit from the evaluator, not the commit of
        the change. A newer change can replace the reference before the
        evaluation. The branch is `ref`, unchanged.
        """
        return {
            "codebase": self.codebase,
            "branch": self.ref,
            "revision": commit,
            "repository": self.getProperty("repository", ""),
            "project": self.getProperty("project", ""),
        }

    @defer.inlineCallbacks
    def _report(self) -> Generator[defer.Deferred[Any], Any, None]:
        if self._jobs:
            yield self.addCompleteLog(
                "jobs",
                "\n".join(
                    f"{job.machine}\t{job.cache_status}\t{job.drv_path}"
                    for job in self._jobs
                ),
            )
        if self._errors:
            yield self.addCompleteLog(
                "eval-errors",
                "\n\n".join(
                    f"{error.attr}: {error.error}" for error in self._errors
                ),
            )

    def getResultSummary(self) -> dict[str, str]:
        return {"step": self.descriptionDone}


#: The cause and the correction for an `absent` or an `unknown` report.
_OLD_MACHINE_LIST = (
    "The machine list of this master is older than the commit. When a "
    "pipeline deploys the host of the master from this commit or a newer "
    "one, the master starts again by itself and evaluates this reference "
    "again. If no pipeline deploys that host, for example because the "
    "signing policy of this reference does not cover it or its pipeline "
    "stopped, deploy the host of the master from this commit or a newer one."
)


def _machine_arguments(machines: Sequence[str]) -> list[str]:
    """Give one `--machine` option for each machine."""
    return [arg for machine in machines for arg in ("--machine", machine)]


class EvalFailed(buildstep.BuildStep):
    """Show the evaluation error of one attribute as a failed build.

    Args:
        attr: The attribute that did not evaluate.
        error: The evaluation error.
    """

    name = "nix-eval-failed"
    renderables = ("attr", "error")

    def __init__(
        self,
        attr: interfaces.IMaybeRenderableType[str],
        error: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.attr = steps_utils.rendered(attr)
        self.error = steps_utils.rendered(error)
        super().__init__(**kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        yield self.addCompleteLog("error", self.error)
        self.descriptionDone = f"{self.attr} failed to evaluate"
        return results.FAILURE
