# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the build host steps, with the buildbot step harness.

The tests check the commands that the steps send to the worker, and how a
step makes a result from the output. `test_steps_deploy.py` tests the
deployment steps.
"""

import json
import types
from collections.abc import Mapping
from typing import Any, cast

from buildbot.process import results
from buildbot.test.steps import ExpectShell
from clan_destiny.buildbot.common.protocol import (
    evaluator as evaluator_protocol,
)
from clan_destiny.buildbot.common.protocol import (
    signer as signer_protocol,
)
from dobles import expect  # type: ignore[import-untyped]
from twisted.internet import defer

from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.codebases.clan_destiny.steps import (
    nix as clan_destiny_steps_nix,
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
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_COMMIT as PROPERTY_NIX_COMMIT,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SIGNED_BY as PROPERTY_NIX_SIGNED_BY,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SOURCE_PATH as PROPERTY_NIX_SOURCE_PATH,
)
from clan_destiny.buildbot.master.steps import nix as steps_nix
from clan_destiny.buildbot.master.steps import utils as steps_utils

from . import harness

DRV = f"/nix/store/{'a' * 32}-nixos-system-nsrv-aaa-shared-25.11.drv"
SOURCE = f"/nix/store/{'b' * 32}-source"
MACHINE = "nsrv-aaa-shared"
OWNED = "wks-aaa-owned"
UNBUILT = "wks-bbb-arm"
ADDED = "nsrv-ccc-added"
OUT_LINK = "out-links/result"
TOPLEVEL = f"/nix/store/{'c' * 32}-nixos-system-nsrv-aaa-shared-25.11"
COMMIT = "a" * 40
REF = "refs/heads/wip"
EVALUATOR_SOCKET = "/run/clan-evaluator/sock"
SIGNER_HOST = "nsrv-bbb-signer"
SIGNER_USER = "clan-signer"
SIGNER_IDENTITY = "/run/credentials/signer-caller"
SIGNER_KNOWN_HOSTS = "/etc/ssh/ssh_known_hosts"
POLICY = "admin"
TRIGGER_PREFIX = "trigger-build-"
FAILED_SCHEDULER = "trigger-eval-failed"
MAX_TIME = 8055
CLIENT_TIMEOUT = 7995
OLD_MACHINE_LIST = (
    "The machine list of this master is older than the commit. When a "
    "pipeline deploys the host of the master from this commit or a newer "
    "one, the master starts again by itself and evaluates this reference "
    "again. If no pipeline deploys that host, for example because the "
    "signing policy of this reference does not cover it or its pipeline "
    "stopped, deploy the host of the master from this commit or a newer one."
)
GENERATION = f"/nix/store/{'d' * 32}-clan-destiny-buildbot-master.json"


class TestBuild(harness.StepTestCase):
    def test_the_command_holds_a_sleep_lock(self) -> None:
        """The command holds a sleep lock, so that the idle host stays awake.

        The lock is on the command and not on the worker unit, because the
        worker stays attached for 30 minutes after the last build.
        """
        self.setup_step(steps_nix.Build(drv_path=DRV, out_link=OUT_LINK))
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-build",
                    [
                        "nix",
                        "build",
                        "-L",
                        "--option",
                        "keep-going",
                        "true",
                        "--out-link",
                        OUT_LINK,
                        f"{DRV}^*",
                    ],
                ),
            ).exit(0)
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())


class TestDropOutLinks(harness.StepTestCase):
    def test_a_failed_removal_is_a_warning(self) -> None:
        """A link that stays costs disk space only, so it is a warning."""
        self.setup_step(steps_nix.DropOutLinks(out_link_dir="out-links"))
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-drop-out-links", ["rm", "-rf", "--", "out-links"]
                ),
            ).exit(1)
        )
        self.expect_outcome(result=results.WARNINGS)
        self.drain(self.run_step())


class _FakeScheduler:
    """A triggerable scheduler that records each call to `trigger`.

    `Triggerable.trigger` returns two deferreds: `(bsid, brids)` and then
    `(results, brids)` (`buildbot/schedulers/triggerable.py`). If buildbot
    cannot create the buildset, the first fails and the second never fires.
    `error` does the same.
    """

    BSID = 1
    BRIDS: Mapping[int, int] = {11: 21}

    def __init__(self, error: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._error = error

    def trigger(self, **kwargs: Any) -> tuple[Any, Any]:
        self.calls.append(kwargs)
        if self._error:
            return defer.fail(RuntimeError("no buildset")), defer.Deferred()
        return (
            defer.succeed((self.BSID, self.BRIDS)),
            defer.succeed((results.SUCCESS, self.BRIDS)),
        )


class TestEvalJobs(harness.StepTestCase):
    """Tests for the step that reads the evaluator records and triggers builds.

    A command on the worker opens the socket, and the tests give the
    records as its standard output. `maxTime` is necessary, because
    nix-eval-jobs has no timeout. Each case gives a record for each machine
    it asks for, except the case for a missing machine.
    """

    def setup_eval_step(
        self,
        error: bool = False,
        machines: list[str] | None = None,
    ) -> None:
        self.eval_machines = [MACHINE, OWNED] if machines is None else machines
        self.setup_step(
            steps_nix.EvalJobs(
                ref=REF,
                machines=self.eval_machines,
                known_machines=[*self.eval_machines, UNBUILT],
                socket_path=EVALUATOR_SOCKET,
                failed_scheduler=FAILED_SCHEDULER,
                trigger_prefix=TRIGGER_PREFIX,
                codebase="clan-destiny",
                client_timeout_sec=CLIENT_TIMEOUT,
                maxTime=MAX_TIME,
            )
        )
        self.schedulers = {
            f"{TRIGGER_PREFIX}{MACHINE}": _FakeScheduler(error),
            f"{TRIGGER_PREFIX}{OWNED}": _FakeScheduler(),
            FAILED_SCHEDULER: _FakeScheduler(),
        }
        self.master.scheduler_manager = types.SimpleNamespace(
            namedServices=self.schedulers
        )
        expect(master_settings).running_generation.and_return(GENERATION).once()

    def expect_eval_command(self, stdout: str, exit_code: int = 0) -> None:
        machine_arguments = [
            argument
            for machine in self.eval_machines
            for argument in ("--machine", machine)
        ]
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-eval-jobs",
                    [
                        "clan-destiny-eval-jobs",
                        "--socket",
                        EVALUATOR_SOCKET,
                        "--ref",
                        REF,
                        "--timeout",
                        str(CLIENT_TIMEOUT),
                        *machine_arguments,
                    ],
                ),
                max_time=MAX_TIME,
                # Buildbot stops a silent command after a default time.
                # A cold evaluation can be silent for longer.
                timeout=cast(int, None),
            )
            .stdout(stdout)
            .exit(exit_code)
        )

    def test_each_record_triggers_its_own_machine(self) -> None:
        """Each machine has a scheduler, with a name from the given prefix.

        `trigger()` starts a build on each builder of the scheduler, so
        each scheduler has one builder.
        """
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_job(MACHINE), _job(OWNED), _done(jobs=2))
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(PROPERTY_NIX_COMMIT, COMMIT)
        self.expect_property(PROPERTY_NIX_SOURCE_PATH, SOURCE)
        self.drain(self.run_step())
        for machine in (MACHINE, OWNED):
            scheduler = self.schedulers[f"{TRIGGER_PREFIX}{machine}"]
            assert len(scheduler.calls) == 1
            assert scheduler.calls[0]["waited_for"] is False

    def test_a_pipeline_is_handed_the_reference_and_the_resolved_commit(
        self,
    ) -> None:
        """The source stamp has the full reference and the resolved commit.

        Buildbot copies the branch into the `branch` property, which
        selects the signing policy. Thus the reference must not change.
        """
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_job(MACHINE), _job(OWNED), _done(jobs=2))
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())
        call = self.schedulers[f"{TRIGGER_PREFIX}{MACHINE}"].calls[0]
        (sourcestamp,) = call["sourcestamps"]
        assert sourcestamp["branch"] == REF
        assert sourcestamp["revision"] == COMMIT
        assert sourcestamp["codebase"] == "clan-destiny"

    def test_a_pipeline_is_handed_the_generation_that_evaluated_it(
        self,
    ) -> None:
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_job(MACHINE), _job(OWNED), _done(jobs=2))
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(
            PROPERTY_MASTER_EVALUATING_GENERATION, GENERATION, "nix-eval-jobs"
        )
        self.drain(self.run_step())
        for machine in (MACHINE, OWNED):
            (call,) = self.schedulers[f"{TRIGGER_PREFIX}{machine}"].calls
            props = call["set_props"]
            handed = props.getProperty(PROPERTY_MASTER_EVALUATING_GENERATION)
            assert handed == GENERATION

    def test_a_pipeline_is_handed_its_machine_s_vars_verdict(self) -> None:
        """Each pipeline gets the vars result of its machine."""
        self.setup_eval_step(machines=[MACHINE, OWNED, "nsrv-bbb-owned"])
        self.schedulers[f"{TRIGGER_PREFIX}nsrv-bbb-owned"] = _FakeScheduler()
        self.expect_eval_command(
            _lines(
                _job(MACHINE),
                _job(
                    OWNED,
                    evaluator_protocol.VarsVerdict(problems=("stale",)),
                ),
                _job(
                    "nsrv-bbb-owned",
                    evaluator_protocol.VarsVerdict(error="no gate"),
                ),
                _done(jobs=3),
            )
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

        def handed(machine: str) -> tuple[Any, Any, Any]:
            (call,) = self.schedulers[f"{TRIGGER_PREFIX}{machine}"].calls
            props = call["set_props"]
            return (
                props.getProperty(PROPERTY_CLAN_GATE_OK),
                props.getProperty(PROPERTY_CLAN_GATE_REPORT),
                props.getProperty(PROPERTY_CLAN_GATE_ERROR),
            )

        assert handed(MACHINE) == (True, [], None)
        assert handed(OWNED) == (False, ["stale"], None)
        assert handed("nsrv-bbb-owned") == (False, [], "no gate")

    def test_shared_vars_that_disagree_are_a_warning(self) -> None:
        """A shared vars problem is a warning, and each pipeline starts."""
        problem = "g: the shared generator is defined differently by m1, m2"
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(
                _job(MACHINE),
                _job(OWNED),
                _done(jobs=2, shared_vars_problems=(problem,)),
            )
        )
        self.expect_outcome(result=results.WARNINGS)
        self.expect_log_file("vars", problem)
        self.drain(self.run_step())
        for machine in (MACHINE, OWNED):
            assert len(self.schedulers[f"{TRIGGER_PREFIX}{machine}"].calls) == 1

    def test_a_buildset_that_cannot_be_created_fails_the_run(self) -> None:
        """The step names the machine that has no buildset."""
        self.setup_eval_step(error=True)
        self.expect_eval_command(
            _lines(_job(MACHINE), _job(OWNED), _done(jobs=2))
        )
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file("unscheduled", MACHINE)
        self.drain(self.run_step())
        self.flushLoggedErrors(RuntimeError)
        assert len(self.schedulers[f"{TRIGGER_PREFIX}{OWNED}"].calls) == 1

    def test_a_machine_reported_twice_fails_the_run(self) -> None:
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_job(MACHINE), _job(MACHINE), _job(OWNED), _done(jobs=3))
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert len(self.schedulers[f"{TRIGGER_PREFIX}{MACHINE}"].calls) == 1

    def test_an_error_record_becomes_a_build_on_the_dummy_builder(
        self,
    ) -> None:
        """An error record is a warning, and the other machines continue."""
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_error(OWNED), _job(MACHINE), _done(jobs=1, errors=1))
        )
        self.expect_outcome(result=results.WARNINGS)
        self.drain(self.run_step())
        assert len(self.schedulers[FAILED_SCHEDULER].calls) == 1
        assert not self.schedulers[f"{TRIGGER_PREFIX}{OWNED}"].calls

    def test_an_absent_machine_is_a_warning_and_not_a_failed_build(
        self,
    ) -> None:
        """An absent machine has a log, and no build on the dummy builder."""
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_absent(OWNED), _job(MACHINE), _done(jobs=1, errors=1))
        )
        self.expect_outcome(
            result=results.WARNINGS,
            state_string=(
                "1 machine(s) triggered, 0 eval error(s), 1 absent machine(s)"
            ),
        )
        self.expect_log_file(
            "absent",
            "The evaluated commit does not have these machines, which this "
            f"master asked for:\n{OWNED}\n"
            f"{OLD_MACHINE_LIST}",
        )
        self.drain(self.run_step())
        assert not self.schedulers[FAILED_SCHEDULER].calls
        assert not self.schedulers[f"{TRIGGER_PREFIX}{OWNED}"].calls
        assert len(self.schedulers[f"{TRIGGER_PREFIX}{MACHINE}"].calls) == 1

    def test_a_machine_that_the_master_does_not_know_is_a_warning(
        self,
    ) -> None:
        """A machine of the commit that is not in the table has a log.

        A machine that the master knows and does not build is not in the
        log.
        """
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(
                _job(MACHINE),
                _job(OWNED),
                _done(jobs=2, unrequested_machines=(ADDED, UNBUILT)),
            )
        )
        self.expect_outcome(
            result=results.WARNINGS,
            state_string=(
                "2 machine(s) triggered, 0 eval error(s), 1 unknown machine(s)"
            ),
        )
        self.expect_log_file(
            "unknown",
            "The evaluated commit has these machines, which this master "
            "does not know. They were not evaluated and have no build:\n"
            f"{ADDED}\n"
            f"{OLD_MACHINE_LIST}",
        )
        self.drain(self.run_step())
        for machine in (MACHINE, OWNED):
            assert len(self.schedulers[f"{TRIGGER_PREFIX}{machine}"].calls) == 1

    def test_an_aggregate_record_is_a_failure_and_not_a_job(self) -> None:
        """The evaluator sends an error with a `drvPath` as an error record."""
        self.setup_eval_step(machines=[MACHINE])
        self.expect_eval_command(
            _lines(_error(MACHINE, drv=True), _done(jobs=0, errors=1))
        )
        self.expect_outcome(result=results.WARNINGS)
        self.drain(self.run_step())
        assert not self.schedulers[f"{TRIGGER_PREFIX}{MACHINE}"].calls
        assert len(self.schedulers[FAILED_SCHEDULER].calls) == 1

    def test_a_machine_never_answered_for_fails_the_run(self) -> None:
        """A machine with no record after `evaluate-done` fails the run.

        Without this check, the run is green and the machine has no build.
        """
        self.setup_eval_step()
        self.expect_eval_command(_lines(_job(MACHINE), _done(jobs=1)))
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert len(self.schedulers[f"{TRIGGER_PREFIX}{MACHINE}"].calls) == 1

    def test_a_fatal_record_fails_the_run_and_triggers_nothing(
        self,
    ) -> None:
        """After a fatal record, the record list is not complete."""
        self.setup_eval_step()
        self.expect_eval_command(
            _lines(_error("", fatal=True), _failure()), exit_code=1
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert not self.schedulers[FAILED_SCHEDULER].calls

    def test_a_truncated_stream_fails_the_run(self) -> None:
        """A stream without `evaluate-done` fails the run."""
        self.setup_eval_step()
        self.expect_eval_command(_lines(_job(MACHINE)), exit_code=1)
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_line_the_step_cannot_read_fails_the_run(self) -> None:
        self.setup_eval_step()
        self.expect_eval_command(
            _lines('{"kind":"job","commit":"short"}', _done(jobs=0))
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_machine_with_no_pipeline_fails_the_run(self) -> None:
        """A record for a machine that the master does not build fails the run.

        An error in a log chunk callback is lost. Thus the step keeps the
        record and fails after the command.
        """
        self.setup_eval_step()
        self.expect_eval_command(_lines(_job_for("wks-bbb-arm"), _done(jobs=1)))
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())


class TestSign(harness.StepTestCase):
    """Tests for the step that asks the signer to sign a system.

    A refusal for a machine in the policy is a failure. The step skips a
    machine outside the policy, because each push builds the full fleet.
    """

    def setup_sign_step(self, in_policy: bool = True) -> None:
        self.setup_step(
            clan_destiny_steps_nix.Sign(
                machine=MACHINE,
                toplevel=TOPLEVEL,
                signer_host=SIGNER_HOST,
                signer_user=SIGNER_USER,
                identity=SIGNER_IDENTITY,
                known_hosts=SIGNER_KNOWN_HOSTS,
                ref=REF,
                policy=POLICY,
                in_policy=in_policy,
            )
        )

    def expect_sign_command(self, exit_code: int, stdout: str = "") -> None:
        """Expect one ssh session to the signer, with the request on its input.

        The request has no commit, because the signer and not the caller
        decides what the signature is for.
        """
        request = signer_protocol.SignRequest(
            op=signer_protocol.Operation.SIGN,
            ref=REF,
            machine=MACHINE,
            toplevel=TOPLEVEL,
        )
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-sign",
                    steps_utils.ssh_command(
                        SIGNER_HOST,
                        identity=SIGNER_IDENTITY,
                        known_hosts=SIGNER_KNOWN_HOSTS,
                        user=SIGNER_USER,
                    ),
                ),
                initial_stdin=request.to_line().decode("utf-8"),
            )
            .stdout(stdout)
            .exit(exit_code)
        )

    def test_a_machine_outside_the_policy_stops_without_asking(
        self,
    ) -> None:
        """The step is skipped, and no command runs."""
        self.setup_sign_step(in_policy=False)
        self.expect_commands()
        self.expect_outcome(result=results.SKIPPED)
        self.drain(self.run_step())
        assert (
            self.get_nth_step(0).getProperty(PROPERTY_NIX_SIGNED_BY, None)
            is None
        )
        assert not clan_destiny_steps_nix.signed(self.get_nth_step(0))

    def test_a_machine_inside_the_policy_is_signed(self) -> None:
        self.setup_sign_step()
        self.expect_sign_command(
            0,
            json.dumps(
                {
                    "kind": "sign-done",
                    "commit": COMMIT,
                    "toplevel": TOPLEVEL,
                    "key_names": ["clan-admin-1"],
                }
            ),
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())
        assert clan_destiny_steps_nix.signed(self.get_nth_step(0))

    def test_a_refusal_inside_the_policy_is_a_hard_failure(self) -> None:
        self.setup_sign_step()
        self.expect_sign_command(1, _REFUSAL)
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_it_asks_the_worker_and_records_the_keys(self) -> None:
        """The step records all key names, because a key rotation uses two."""
        self.setup_sign_step()
        self.expect_sign_command(
            0,
            json.dumps(
                {
                    "kind": "sign-done",
                    "commit": COMMIT,
                    "toplevel": TOPLEVEL,
                    "key_names": ["clan-admin-1"],
                }
            ),
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(PROPERTY_NIX_SIGNED_BY, ["clan-admin-1"])
        self.drain(self.run_step())

    def test_a_refusal_fails_the_step(self) -> None:
        """A refusal for a reference that moved fails the step."""
        self.setup_sign_step()
        self.expect_sign_command(1, _REFUSAL)
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert not clan_destiny_steps_nix.signed(self.get_nth_step(0))

    def test_a_session_that_never_reached_the_signer_fails(self) -> None:
        """ssh fails with status 255 and no output."""
        self.setup_sign_step()
        self.expect_sign_command(255)
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert not clan_destiny_steps_nix.signed(self.get_nth_step(0))

    def test_a_signature_under_a_failed_status_is_not_believed(
        self,
    ) -> None:
        """The copy step reads the property, so the property must stay unset."""
        self.setup_sign_step()
        self.expect_sign_command(
            1,
            json.dumps(
                {
                    "kind": "sign-done",
                    "commit": COMMIT,
                    "toplevel": TOPLEVEL,
                    "key_names": ["clan-admin-1"],
                }
            ),
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())
        assert not clan_destiny_steps_nix.signed(self.get_nth_step(0))


#: The line that the signer writes when it refuses.
_REFUSAL = json.dumps(
    {
        "kind": "failure",
        "error": f"{REF} points at {COMMIT}, and no evaluation of that "
        "commit is on record",
    }
)


def test_ssh_command_reads_host_keys_from_known_hosts_only() -> None:
    """Without `GlobalKnownHostsFile=/dev/null`, ssh also accepts a host key
    from `/etc/ssh/ssh_known_hosts`."""
    argv = steps_utils.ssh_command(
        target=SIGNER_HOST,
        identity=SIGNER_IDENTITY,
        known_hosts="/run/clan-destiny/known_hosts",
    )
    assert "UserKnownHostsFile=/run/clan-destiny/known_hosts" in argv
    assert "GlobalKnownHostsFile=/dev/null" in argv
    assert "StrictHostKeyChecking=yes" in argv


def test_ssh_command_reads_no_configuration_file() -> None:
    """A `Host` block of a configuration file can change the host name,
    the port or the proxy of the connection."""
    argv = steps_utils.ssh_command(
        target=SIGNER_HOST,
        identity=SIGNER_IDENTITY,
        known_hosts="/run/clan-destiny/known_hosts",
    )
    assert argv[:3] == ["ssh", "-F", "none"]


def _job(
    machine: str,
    vars: evaluator_protocol.VarsVerdict | None = None,
) -> str:
    return (
        evaluator_protocol.JobRecord(
            commit=COMMIT,
            source_path=SOURCE,
            machine=machine,
            drv_path=DRV,
            out_path=TOPLEVEL,
            cache_status=evaluator_protocol.CacheStatus.NOT_BUILT,
            vars=vars or evaluator_protocol.VarsVerdict(),
        )
        .to_line()
        .decode()
    )


def _locked(step: str, command: list[str]) -> list[str]:
    """Return the command with the sleep lock, as the step sends it.

    The harness has no builder, so the lock reason gives only the step name.
    """
    return steps_utils.inhibited(command, who=step)


def _error(attr: str, drv: bool = False, fatal: bool = False) -> str:
    return (
        evaluator_protocol.JobError(
            commit=COMMIT,
            source_path=SOURCE,
            attr=attr,
            error="error: nope" + (f" ({DRV})" if drv else ""),
            fatal=fatal,
        )
        .to_line()
        .decode()
    )


def _absent(machine: str) -> str:
    return (
        evaluator_protocol.JobError(
            commit=COMMIT,
            source_path=SOURCE,
            attr=machine,
            error=f"{machine} is not in `nixosConfigurations` at {COMMIT}",
            absent=True,
        )
        .to_line()
        .decode()
    )


def _done(
    jobs: int,
    errors: int = 0,
    shared_vars_problems: tuple[str, ...] = (),
    unrequested_machines: tuple[str, ...] = (),
) -> str:
    return (
        evaluator_protocol.EvaluateDone(
            commit=COMMIT,
            source_path=SOURCE,
            jobs=jobs,
            errors=errors,
            shared_vars_problems=shared_vars_problems,
            unrequested_machines=unrequested_machines,
        )
        .to_line()
        .decode()
    )


def _failure() -> str:
    """Return nothing, because the command writes its failure to standard error.

    `_lines` drops the empty string.
    """
    return ""


def _lines(*messages: str) -> str:
    return "".join(
        message if message.endswith("\n") else f"{message}\n"
        for message in messages
        if message
    )


def _job_for(machine: str) -> str:
    return _job(machine)
