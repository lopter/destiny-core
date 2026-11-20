# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the steps that copy a closure from the build host and activate it.

The copy and the root registration hold the sleep lock, and the probe and
the activation do not. Some steps read properties or database rows, so
their tests set those and expect no command.
"""

import json
import re
from typing import Any

from buildbot.process import results
from buildbot.test import fakedb
from buildbot.test.steps import ExpectShell
from clan_destiny.deploy_agent import protocol as deploy_protocol

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    settings,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.steps import (
    clan as steps_clan,
)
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
    PROPERTY_OUT_PATH as PROPERTY_NIX_OUT_PATH,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SIGNED_BY as PROPERTY_NIX_SIGNED_BY,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils

from . import harness

OWNED = "wks-aaa-owned"
TOPLEVEL = f"/nix/store/{'c' * 32}-nixos-system-{OWNED}-25.11"
OLDER = f"/nix/store/{'d' * 32}-nixos-system-{OWNED}-25.11"
NEWER = f"/nix/store/{'e' * 32}-nixos-system-{OWNED}-25.11"
POLICY = "admin"
#: The agent replies with one string, not with the list of the signing step.
AGENT_SIGNER = "clan-admin-1"
IDENTITY = "/run/credentials/deploy/id"
KNOWN_HOSTS = "/run/credentials/deploy/known_hosts"
PIPELINE = constants.builder_build_name(OWNED)
PIPELINE_ID = 501
#: A branch of an owner, which selects a policy of the test table.
BRANCH = "refs/heads/owner-a/wip"
OWNER_POLICY = "user-owner-a"
SIGNED_BY = ["clan-user-owner-a-1"]
SHARED_SIGNED_BY = ["clan-admin-1"]
EVALUATING_GENERATION = f"/nix/store/{'f' * 32}-buildbot-master.json"


#: Buildbot reads a `None` timeout as no silence timeout. The harness types
#: the argument as `int`, thus `Any`.
NO_SILENCE_TIMEOUT: Any = None


def _locked(step: str, command: list[str]) -> list[str]:
    """Return the command with the sleep lock, as the step sends it.

    The harness has no builder, so the lock reason gives only the step name.
    """
    return steps_utils.inhibited(command, who=step)


def _ssh(target: str) -> list[str]:
    return steps_utils.ssh_command(
        target, identity=IDENTITY, known_hosts=KNOWN_HOSTS
    )


class _PipelineRows:
    """Make the database rows of pipeline builds for the deploy steps."""

    @staticmethod
    def build(
        *,
        buildid: int,
        number: int,
        result: int,
        signed_by: list[str] | None,
        branch: str = BRANCH,
        toplevel: str | None = TOPLEVEL,
        gate_ok: bool | None = True,
        report: list[str] | None = None,
        evaluating_generation: str | None = None,
    ) -> list[Any]:
        """Return the rows of one pipeline build.

        `signed_by` has no default, because a build without a signature
        is refused. Each case must say if it wants that.
        """
        rows: list[Any] = [
            fakedb.Build(
                id=buildid,
                number=number,
                builderid=PIPELINE_ID,
                masterid=fakedb.FakeDBConnector.MASTER_ID,
                workerid=400,
                buildrequestid=300,
                results=result,
                complete_at=1304262233,
            ),
            fakedb.BuildProperty(buildid=buildid, name="branch", value=branch),
        ]
        if toplevel is not None:
            rows.append(
                fakedb.BuildProperty(
                    buildid=buildid,
                    name=PROPERTY_NIX_OUT_PATH,
                    value=toplevel,
                )
            )
        if signed_by is not None:
            rows.append(
                fakedb.BuildProperty(
                    buildid=buildid,
                    name=PROPERTY_NIX_SIGNED_BY,
                    value=signed_by,
                )
            )
        if evaluating_generation is not None:
            rows.append(
                fakedb.BuildProperty(
                    buildid=buildid,
                    name=PROPERTY_MASTER_EVALUATING_GENERATION,
                    value=evaluating_generation,
                )
            )
        if gate_ok is not None:
            rows.append(
                fakedb.BuildProperty(
                    buildid=buildid,
                    name=PROPERTY_CLAN_GATE_OK,
                    value=gate_ok,
                )
            )
            rows.append(
                fakedb.BuildProperty(
                    buildid=buildid,
                    name=PROPERTY_CLAN_GATE_REPORT,
                    value=report or [],
                )
            )
        return rows

    @staticmethod
    def builder() -> Any:
        return fakedb.Builder(id=PIPELINE_ID, name=PIPELINE)


class TestVarsVerdict(harness.StepTestCase):
    """Tests for the step that makes a result from the vars verdict.

    Stale vars give WARNINGS. A gate error or no verdict gives FAILURE.
    """

    def setup_verdict(self, values: dict[str, Any]) -> None:
        self.setup_step(steps_clan.VarsVerdict())
        assert self.build is not None
        for name, value in values.items():
            self.build.setProperty(name, value, "Trigger")
        self.expect_commands()

    def test_a_current_machine_passes(self) -> None:
        self.setup_verdict(
            {
                PROPERTY_CLAN_GATE_OK: True,
                PROPERTY_CLAN_GATE_REPORT: [],
                PROPERTY_CLAN_GATE_ERROR: None,
            }
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_stale_machine_is_a_warning_and_not_a_failure(self) -> None:
        self.setup_verdict(
            {
                PROPERTY_CLAN_GATE_OK: False,
                PROPERTY_CLAN_GATE_REPORT: ["password/secret is missing"],
                PROPERTY_CLAN_GATE_ERROR: None,
            }
        )
        self.expect_outcome(result=results.WARNINGS)
        self.expect_log_file("gate", "password/secret is missing")
        self.drain(self.run_step())

    def test_a_gate_that_did_not_run_halts(self) -> None:
        self.setup_verdict(
            {
                PROPERTY_CLAN_GATE_OK: False,
                PROPERTY_CLAN_GATE_REPORT: [],
                PROPERTY_CLAN_GATE_ERROR: "flake.lock is stale",
            }
        )
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file(
            "gate", re.compile(".*did not run.*flake.lock is stale")
        )
        self.drain(self.run_step())

    def test_no_verdict_at_all_halts(self) -> None:
        self.setup_verdict({})
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file("gate", "this build carries no vars verdict")
        self.drain(self.run_step())


class TestCopy(harness.StepTestCase):
    """The copy has no silence timeout, and a deadline from the settings.

    The receiver substitutes paths in one silent call, and a first copy
    can take hours.
    """

    STORE = "grpc://nsrv-aaa-shared:62011"

    def test_it_probes_then_copies_under_the_lock(self) -> None:
        self.setup_step(
            clan_destiny_steps_nix.Copy(toplevel=TOPLEVEL, store=self.STORE)
        )
        max_time = settings.current().deploy.copy_max_time_sec
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-copy",
                    ["nix", "store", "info", "--store", self.STORE],
                ),
                timeout=NO_SILENCE_TIMEOUT,
                max_time=max_time,
            ).exit(0),
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-copy",
                    [
                        "nix",
                        "copy",
                        "--to",
                        self.STORE,
                        "--substitute-on-destination",
                        TOPLEVEL,
                    ],
                ),
                timeout=NO_SILENCE_TIMEOUT,
                max_time=max_time,
            ).exit(0),
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_an_unavailable_store_fails_before_the_copy(self) -> None:
        self.setup_step(
            clan_destiny_steps_nix.Copy(
                toplevel=TOPLEVEL, store=self.STORE, maxTime=60
            )
        )
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-copy",
                    ["nix", "store", "info", "--store", self.STORE],
                ),
                timeout=NO_SILENCE_TIMEOUT,
                max_time=60,
            ).exit(1),
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())


class TestAddSignatures(harness.StepTestCase):
    """The deploy agent of the build host does the work and reports it.
    The step turns the report into a result and its logs."""

    RECEIVER = "nsrv-aaa-receiver.example.invalid"
    UNIT = f"/nix/store/{'f' * 32}-unit-sshd.service"

    def run_add_signatures(
        self,
        *,
        exit_code: int,
        stdout: str = "",
        stderr: str = "",
        result: int,
        state_string: str | None = None,
    ) -> None:
        self.setup_step(
            clan_destiny_steps_nix.AddSignatures(
                machine=OWNED,
                toplevel=TOPLEVEL,
                receiver=self.RECEIVER,
                identity=IDENTITY,
                known_hosts=KNOWN_HOSTS,
            )
        )
        assert self.build is not None
        request_id = f"buildbot/{self.build.number}/nix-add-signatures-{OWNED}"
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked(
                    "nix-add-signatures",
                    [
                        "clan-destiny-deploy-agent",
                        "reconcile-signatures",
                        "--machine",
                        OWNED,
                        "--toplevel",
                        TOPLEVEL,
                        "--receiver",
                        self.RECEIVER,
                        "--identity",
                        IDENTITY,
                        "--known-hosts",
                        KNOWN_HOSTS,
                        "--request-id",
                        request_id,
                    ],
                ),
                max_time=settings.current().deploy.add_signatures_max_time_sec,
            )
            .stdout(stdout)
            .stderr(stderr)
            .exit(exit_code)
        )
        self.expect_outcome(result=result, state_string=state_string)

    def report(self, **fields: Any) -> str:
        defaults: dict[str, Any] = {
            "machine": OWNED,
            "entries": 0,
            "added": 0,
            "refused": (),
            "unsigned": (),
            "request_bytes": 0,
            "repair": None,
        }
        return (
            deploy_protocol.ReconcileSignaturesReport(
                **(defaults | fields)
            ).to_line()
            + "\n"
        )

    def repair_log(self) -> "re.Pattern[str]":
        """Match a `repair` log that gives the whole command."""
        return re.compile(
            ".*\n\nOn the build host, as an administrator who can ssh as "
            f"root to {self.RECEIVER}, run:\n\n"
            "  clan-destiny buildbot repair-signatures \\\\\n"
            f"    --receiver {self.RECEIVER} \\\\\n"
            f"    --toplevel {TOPLEVEL}\n\n"
            "then rebuild this build\\.\n$",
            re.DOTALL,
        )

    def test_nothing_to_repair_is_a_success(self) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(entries=1400, request_bytes=330_000),
            result=results.SUCCESS,
            state_string="nothing to repair",
        )
        self.drain(self.run_step())

    def test_added_signatures_are_a_success(self) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(entries=1400, added=46, request_bytes=330_000),
            result=results.SUCCESS,
            state_string="added 46 signatures",
        )
        self.drain(self.run_step())

    def test_a_refused_signature_is_a_warning(self) -> None:
        refusal = deploy_protocol.Refusal(
            path=self.UNIT, key_name="clan-admin-1", reason="does not verify"
        )
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(entries=1, refused=(refusal,)),
            result=results.WARNINGS,
            state_string="nothing added (warnings)",
        )
        self.expect_log_file(
            "refused", f"{self.UNIT} clan-admin-1: does not verify\n"
        )
        self.drain(self.run_step())
        assert "repair" not in self.get_nth_step(0).logs

    def test_a_path_no_copy_vouches_for_is_a_warning(self) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(unsigned=(self.UNIT,)),
            result=results.WARNINGS,
            state_string="nothing added, 1 paths unsigned (warnings)",
        )
        self.expect_log_file(
            "unsigned", re.compile(f".*\n{self.UNIT}\n$", re.DOTALL)
        )
        self.drain(self.run_step())
        assert "repair" not in self.get_nth_step(0).logs

    def test_added_signatures_and_unsigned_paths_are_a_warning(self) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(
                entries=1400,
                added=46,
                unsigned=(self.UNIT,),
                request_bytes=330_000,
            ),
            result=results.WARNINGS,
            state_string="added 46 signatures, 1 paths unsigned (warnings)",
        )
        self.drain(self.run_step())

    def test_a_request_too_long_needs_a_repair(self) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(
                entries=30000,
                request_bytes=5_000_000,
                repair=deploy_protocol.RepairReason.REQUEST_TOO_LONG,
            ),
            result=results.FAILURE,
        )
        self.expect_log_file("repair", self.repair_log())
        self.drain(self.run_step())

    def test_a_receiver_that_does_not_allow_the_operation_needs_a_repair(
        self,
    ) -> None:
        self.run_add_signatures(
            exit_code=0,
            stdout=self.report(
                entries=1,
                request_bytes=200,
                repair=deploy_protocol.RepairReason.AGENT_REFUSED_OPERATION,
            ),
            result=results.FAILURE,
        )
        self.expect_log_file("repair", self.repair_log())
        self.drain(self.run_step())

    def test_another_failure_needs_no_repair(self) -> None:
        self.run_add_signatures(
            exit_code=1,
            stderr="Error: could not read the closure\n",
            result=results.FAILURE,
        )
        self.drain(self.run_step())
        assert "repair" not in self.get_nth_step(0).logs

    def test_an_output_without_a_report_is_a_failure(self) -> None:
        self.run_add_signatures(
            exit_code=0, stdout="reading\n", result=results.FAILURE
        )
        self.drain(self.run_step())


class TestRegisterRoot(harness.StepTestCase):
    """Tests for the request to a receiver to register a GC root."""

    RECEIVER = "nsrv-aaa-shared"

    def setup_register_root(self) -> deploy_protocol.RegisterRootRequest:
        self.setup_step(
            clan_destiny_steps_nix.RegisterRoot(
                machine=OWNED,
                toplevel=TOPLEVEL,
                receiver=self.RECEIVER,
                identity=IDENTITY,
                known_hosts=KNOWN_HOSTS,
            )
        )
        assert self.build is not None
        return deploy_protocol.RegisterRootRequest(
            machine=OWNED,
            toplevel=TOPLEVEL,
            request_id=(
                f"buildbot/{self.build.number}/nix-register-root-{OWNED}"
            ),
        )

    def expect_request(
        self,
        request: deploy_protocol.RegisterRootRequest,
        exit_code: int,
        stdout: str,
    ) -> None:
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_locked("nix-register-root", _ssh(self.RECEIVER)),
                initial_stdin=request.to_line() + "\n",
                max_time=settings.current().deploy.register_root_max_time_sec,
            )
            .stdout(stdout)
            .exit(exit_code)
        )

    def reply(self) -> str:
        return deploy_protocol.RegisterRootResult(
            machine=OWNED,
            root=1,
            signer=AGENT_SIGNER,
            signer_policy=POLICY,
        ).to_line()

    def test_it_sends_register_root(self) -> None:
        self.expect_request(self.setup_register_root(), 0, self.reply())
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_an_answer_with_no_sentinel_is_a_failure(self) -> None:
        """Exit status 0 without the sentinel line of the agent is a failure."""
        self.expect_request(
            self.setup_register_root(), 0, "verifying the closure"
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_refused_request_fails_the_step(self) -> None:
        self.expect_request(self.setup_register_root(), 1, "")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_reply_to_another_operation_fails_the_step(self) -> None:
        self.expect_request(
            self.setup_register_root(),
            0,
            deploy_protocol.PingResult(
                machine=OWNED, accepted_keys=(AGENT_SIGNER,)
            ).to_line(),
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())


class TestDeployProbe(harness.StepTestCase):
    """Only a target that cannot be reached is offline.

    ssh exits with 255 when it cannot connect and when sshd refuses the key.
    A refusal needs a fix, so it is a failure.
    """

    TARGET = "wks-aaa-owned.example"

    def setup_probe(self, exit_code: int, stdout: str, stderr: str) -> None:
        self.setup_step(
            steps_clan.DeployProbe(
                machine=OWNED,
                target=self.TARGET,
                identity=IDENTITY,
                known_hosts=KNOWN_HOSTS,
            )
        )
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_ssh(self.TARGET),
                initial_stdin=deploy_protocol.PingRequest().to_line() + "\n",
                max_time=settings.current().deploy.probe_max_time_sec,
            )
            .stdout(stdout)
            .stderr(stderr)
            .exit(exit_code)
        )

    def ping(self, machine: str = OWNED) -> str:
        return deploy_protocol.PingResult(
            machine=machine, accepted_keys=(AGENT_SIGNER,)
        ).to_line()

    def test_an_answering_agent_is_online(self) -> None:
        self.setup_probe(0, self.ping(), "")
        self.expect_property(PROPERTY_CLAN_ONLINE, True, "clan-deploy-probe")
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_an_agent_a_release_older_is_online(self) -> None:
        """A ping reply without key names is sufficient."""
        self.setup_probe(
            0,
            deploy_protocol.SENTINEL
            + json.dumps({"op": "ping", "machine": OWNED})
            + "\n",
            "",
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_an_unreachable_target_is_skipped(self) -> None:
        self.setup_probe(
            255,
            "",
            f"ssh: connect to host {self.TARGET} port 22: "
            "Connection timed out\n",
        )
        self.expect_property(PROPERTY_CLAN_ONLINE, False, "clan-deploy-probe")
        self.expect_outcome(result=results.SKIPPED)
        self.drain(self.run_step())

    def offline(self, stderr: str) -> None:
        """Run the probe with an ssh error, and expect SKIPPED."""
        self.setup_probe(255, "", stderr)
        self.expect_property(PROPERTY_CLAN_ONLINE, False, "clan-deploy-probe")
        self.expect_outcome(result=results.SKIPPED)
        self.drain(self.run_step())

    def refused(self, stderr: str) -> None:
        """Run the probe with an ssh error, and expect FAILURE."""
        self.setup_probe(255, "", stderr)
        self.expect_property(PROPERTY_CLAN_ONLINE, False, "clan-deploy-probe")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_refused_tcp_connection_is_offline(self) -> None:
        self.offline(
            f"ssh: connect to host {self.TARGET} port 22: Connection refused\n"
        )

    def test_a_target_without_a_route_is_offline(self) -> None:
        self.offline(
            f"ssh: connect to host {self.TARGET} port 22: No route to host\n"
        )

    def test_a_name_that_does_not_resolve_is_offline(self) -> None:
        self.offline(
            f"ssh: Could not resolve hostname {self.TARGET}: "
            "Name or service not known\n"
        )

    def test_a_connection_that_sshd_drops_is_a_failure(self) -> None:
        """sshd accepted the TCP connection, then dropped it.

        sshd does this for `PerSourcePenalties`, for example after some
        refused keys. Thus the target is not offline.
        """
        self.refused(
            "Not allowed at this time\r\n"
            "Connection closed by 100.64.0.7 port 22\n"
        )

    def test_the_older_message_for_a_dropped_connection_is_a_failure(
        self,
    ) -> None:
        self.refused(
            "kex_exchange_identification: Connection closed by remote host\n"
        )

    def test_a_reset_connection_is_a_failure(self) -> None:
        self.refused("Connection reset by 100.64.0.7 port 22\n")

    def test_a_timeout_after_the_tcp_connect_is_a_failure(self) -> None:
        """A timeout during the banner exchange means that sshd is there."""
        self.refused(
            "Connection timed out during banner exchange\n"
            "Connection to 100.64.0.7 port 22 timed out\n"
        )

    def test_a_connect_error_that_ssh_did_not_write_is_a_failure(
        self,
    ) -> None:
        """Text from the far end that looks like a connect error is not one.

        The pattern matches only a line that begins with `ssh: `.
        """
        self.refused(
            "agent: connect to host db port 5432: Connection refused\n"
        )

    def test_a_refused_key_is_a_failure(self) -> None:
        self.setup_probe(
            255, "", f"root@{self.TARGET}: Permission denied (publickey).\n"
        )
        self.expect_property(PROPERTY_CLAN_ONLINE, False, "clan-deploy-probe")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_host_key_that_does_not_match_is_a_failure(self) -> None:
        self.setup_probe(255, "", "Host key verification failed.\n")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_an_agent_that_answers_for_another_machine_is_a_failure(
        self,
    ) -> None:
        self.setup_probe(0, self.ping("nsrv-aaa-shared"), "")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())


class TestDeploy(harness.StepTestCase):
    """Tests for the activation step and the properties it sets."""

    TARGET = "wks-aaa-owned.example"
    GENERATION = 42
    LABEL = "25.11.20260101.0000000"
    SOURCE_BUILD = 7

    def setup_deploy_step(
        self,
        action: str = "switch",
        rows: list[Any] | None = None,
        source_build: int | None = SOURCE_BUILD,
    ) -> None:
        self.drain(
            self.master.db.insert_test_data(
                [_PipelineRows.builder(), *(rows or [])]
            )
        )
        self.setup_step(
            steps_clan.Deploy(
                machine=OWNED,
                target=self.TARGET,
                toplevel=TOPLEVEL,
                pipeline_builder=PIPELINE,
                identity=IDENTITY,
                known_hosts=KNOWN_HOSTS,
                action=action,
            )
        )
        assert self.build is not None
        self.build.setProperty("branch", BRANCH, "Build")
        if source_build is not None:
            self.build.setProperty(
                PROPERTY_CLAN_SOURCE_BUILD, source_build, "Trigger"
            )

    def expect_request(
        self,
        exit_code: int,
        stdout: str,
        action: deploy_protocol.Action = deploy_protocol.Action.SWITCH,
    ) -> None:
        assert self.build is not None
        request = deploy_protocol.DeployRequest(
            toplevel=TOPLEVEL,
            action=action,
            request_id=f"buildbot/{self.build.number}/clan-deploy",
        )
        self.expect_commands(
            ExpectShell(
                workdir="wkdir",
                command=_ssh(self.TARGET),
                initial_stdin=request.to_line() + "\n",
                max_time=settings.current().deploy.activate_max_time_sec,
            )
            .stdout(stdout)
            .exit(exit_code)
        )

    def reply(self, generation: int = GENERATION) -> str:
        return deploy_protocol.DeployResult(
            machine=OWNED,
            generation=generation,
            label=self.LABEL,
            signer=AGENT_SIGNER,
            signer_policy=POLICY,
            action=deploy_protocol.Action.SWITCH,
        ).to_line()

    def test_an_activation_records_the_generation_and_the_label(self) -> None:
        """The generation is a boot entry, and the label identifies the build.

        The retention slot of a receiver is a different number.
        """
        self.setup_deploy_step()
        self.expect_request(0, "activating the configuration\n" + self.reply())
        self.expect_property(
            PROPERTY_CLAN_GENERATION, self.GENERATION, "clan-deploy"
        )
        self.expect_property(PROPERTY_CLAN_LABEL, self.LABEL, "clan-deploy")
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_reply_field_this_master_does_not_know_is_ignored(
        self,
    ) -> None:
        self.setup_deploy_step()
        newer = json.loads(self.reply()[len(deploy_protocol.SENTINEL) :])
        newer["reported_by_a_later_release"] = True
        self.expect_request(0, deploy_protocol.SENTINEL + json.dumps(newer))
        self.expect_property(
            PROPERTY_CLAN_GENERATION, self.GENERATION, "clan-deploy"
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_reply_forged_by_the_activation_is_not_believed(self) -> None:
        """The step reads only the last sentinel line.

        The closure writes the activation journal before the reply, and it
        can write a line that looks like a reply.
        """
        self.setup_deploy_step()
        forged = self.reply(generation=999)
        self.expect_request(0, f"{forged}\nswitching\n{self.reply()}")
        self.expect_property(
            PROPERTY_CLAN_GENERATION, self.GENERATION, "clan-deploy"
        )
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_boot_action_is_sent_as_the_agent_spells_it(self) -> None:
        self.setup_deploy_step(action="boot")
        self.expect_request(0, self.reply(), action=deploy_protocol.Action.BOOT)
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_an_action_the_agent_does_not_implement_fails_the_step(
        self,
    ) -> None:
        """The step refuses the action before it connects."""
        self.setup_deploy_step(action="reboot")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_an_answer_with_no_sentinel_is_a_failure(self) -> None:
        self.setup_deploy_step()
        self.expect_request(0, "activating the configuration")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_reply_missing_a_field_the_step_reads_is_a_failure(
        self,
    ) -> None:
        self.setup_deploy_step()
        self.expect_request(
            0,
            deploy_protocol.SENTINEL
            + json.dumps(
                {
                    "op": "deploy",
                    "machine": OWNED,
                    "label": self.LABEL,
                    "signer": AGENT_SIGNER,
                    "signer_policy": POLICY,
                    "action": "switch",
                }
            ),
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_reply_to_another_operation_is_a_failure(self) -> None:
        self.setup_deploy_step()
        self.expect_request(
            0,
            deploy_protocol.PingResult(
                machine=OWNED, accepted_keys=(AGENT_SIGNER,)
            ).to_line(),
        )
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_refused_request_fails_the_step(self) -> None:
        self.setup_deploy_step()
        self.expect_request(1, "")
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())

    def test_a_newer_closure_supersedes_this_one(self) -> None:
        """The step is skipped before it connects, and names the newer build."""
        self.setup_deploy_step(
            rows=_PipelineRows.build(
                buildid=701,
                number=self.SOURCE_BUILD + 1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
                toplevel=NEWER,
            )
        )
        self.expect_outcome(result=results.SKIPPED)
        self.expect_log_file(
            "superseded", re.compile(rf"{re.escape(PIPELINE)} #8 ")
        )
        self.drain(self.run_step())

    def test_a_newer_build_of_the_same_closure_does_not_supersede(
        self,
    ) -> None:
        self.setup_deploy_step(
            rows=_PipelineRows.build(
                buildid=702,
                number=self.SOURCE_BUILD + 1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
        )
        self.expect_request(0, self.reply())
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_newer_unsigned_build_supersedes_this_one(self) -> None:
        """The policy no longer covers the machine, so nothing deploys."""
        self.setup_deploy_step(
            rows=_PipelineRows.build(
                buildid=703,
                number=self.SOURCE_BUILD + 1,
                result=results.SUCCESS,
                signed_by=None,
            )
        )
        self.expect_outcome(result=results.SKIPPED)
        self.drain(self.run_step())

    def test_an_older_or_running_build_does_not_supersede(self) -> None:
        """Only a completed build newer than the source build counts.

        The pipeline build starts this deployment before it completes.
        """
        self.setup_deploy_step(
            rows=_PipelineRows.build(
                buildid=704,
                number=self.SOURCE_BUILD - 1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
                toplevel=OLDER,
            )
        )
        self.expect_request(0, self.reply())
        self.expect_outcome(result=results.SUCCESS)
        self.drain(self.run_step())

    def test_a_deployment_that_does_not_know_its_source_fails(self) -> None:
        self.setup_deploy_step(source_build=None)
        self.expect_outcome(result=results.FAILURE)
        self.drain(self.run_step())


class TestResolveDeployInputs(harness.StepTestCase):
    """A forced deployment deploys, or it fails and gives the reason.

    If the step resolves nothing, the activation reads the default
    properties, skips, and the build succeeds. These tests prevent that.
    """

    def _setup(self, rows: list[Any], branch: str = BRANCH) -> None:
        self.drain(
            self.master.db.insert_test_data([_PipelineRows.builder(), *rows])
        )
        self.setup_step(
            steps_clan.ResolveDeployInputs(
                machine=OWNED, pipeline_builder=PIPELINE
            )
        )
        assert self.build is not None
        self.build.setProperty("branch", branch, "Build")
        self.expect_commands()

    def test_it_takes_the_newest_pipeline_build_of_that_branch(self) -> None:
        """The step also records the build number for the superseded check."""
        self._setup(
            _PipelineRows.build(
                buildid=601,
                number=1,
                result=results.SUCCESS,
                toplevel=OLDER,
                signed_by=SIGNED_BY,
            )
            + _PipelineRows.build(
                buildid=602,
                number=2,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(PROPERTY_NIX_OUT_PATH, TOPLEVEL)
        self.expect_property(PROPERTY_CLAN_GATE_OK, True)
        self.expect_property(PROPERTY_CLAN_SOURCE_BUILD, 2)
        self.drain(self.run_step())

    def test_it_takes_the_generation_that_evaluated_the_pipeline(
        self,
    ) -> None:
        self._setup(
            _PipelineRows.build(
                buildid=606,
                number=1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
                evaluating_generation=EVALUATING_GENERATION,
            )
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(
            PROPERTY_MASTER_EVALUATING_GENERATION,
            EVALUATING_GENERATION,
            "clan-deploy-inputs",
        )
        self.drain(self.run_step())

    def test_a_pipeline_without_a_generation_gives_none(self) -> None:
        self._setup(
            _PipelineRows.build(
                buildid=607,
                number=1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_no_property(PROPERTY_MASTER_EVALUATING_GENERATION)
        self.drain(self.run_step())

    def test_it_ignores_a_build_of_another_branch(self) -> None:
        """The reference selects the signing policy, so it selects the build."""
        self._setup(
            _PipelineRows.build(
                buildid=611,
                number=1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
            + _PipelineRows.build(
                buildid=612,
                number=2,
                result=results.SUCCESS,
                signed_by=SHARED_SIGNED_BY,
                branch=constants.SHARED_BRANCH,
                toplevel=NEWER,
            )
        )
        self.expect_outcome(result=results.SUCCESS)
        self.expect_property(PROPERTY_NIX_OUT_PATH, TOPLEVEL)
        self.drain(self.run_step())

    def test_a_stale_verdict_is_carried_and_not_discarded(self) -> None:
        """The step keeps a stale verdict, and the deployment skips."""
        self._setup(
            _PipelineRows.build(
                buildid=621,
                number=1,
                result=results.WARNINGS,
                signed_by=SIGNED_BY,
                gate_ok=False,
                report=["password/secret is missing"],
            )
        )
        self.expect_outcome(result=results.WARNINGS)
        self.expect_property(PROPERTY_NIX_OUT_PATH, TOPLEVEL)
        self.expect_property(PROPERTY_CLAN_GATE_OK, False)
        self.drain(self.run_step())

    def test_a_failed_pipeline_is_not_a_source(self) -> None:
        self._setup(
            _PipelineRows.build(
                buildid=631,
                number=1,
                result=results.FAILURE,
                signed_by=None,
                gate_ok=None,
            )
        )
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file(
            "passed-over", re.compile(r".*did not succeed.*: #1 \(failure\)$")
        )
        self.drain(self.run_step())

    def test_a_newer_failed_build_is_passed_over_with_a_warning(
        self,
    ) -> None:
        """The step deploys the older closure, and names the newer build.

        The newer build did not copy its closure to the zone cache.
        """
        self._setup(
            _PipelineRows.build(
                buildid=651,
                number=1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
            + _PipelineRows.build(
                buildid=652,
                number=2,
                result=results.FAILURE,
                signed_by=None,
                toplevel=NEWER,
            )
            + _PipelineRows.build(
                buildid=653,
                number=3,
                result=results.EXCEPTION,
                signed_by=None,
                toplevel=NEWER,
            )
        )
        self.expect_outcome(
            result=results.WARNINGS,
            state_string=(
                f"from {PIPELINE} #1, newer failed: #3 (exception), "
                "#2 (failure) (warnings)"
            ),
        )
        self.expect_property(PROPERTY_NIX_OUT_PATH, TOPLEVEL)
        self.expect_property(PROPERTY_CLAN_GATE_OK, True)
        self.expect_property(PROPERTY_CLAN_SOURCE_BUILD, 1)
        self.expect_log_file(
            "passed-over",
            re.compile(r".*: #3 \(exception\), #2 \(failure\)$"),
        )
        self.drain(self.run_step())

    def test_a_failed_build_of_another_branch_is_not_named(self) -> None:
        """Only the builds of the deployed reference count."""
        self._setup(
            _PipelineRows.build(
                buildid=661,
                number=1,
                result=results.SUCCESS,
                signed_by=SIGNED_BY,
            )
            + _PipelineRows.build(
                buildid=662,
                number=2,
                result=results.FAILURE,
                signed_by=None,
                branch=constants.SHARED_BRANCH,
                toplevel=NEWER,
            )
        )
        self.expect_outcome(
            result=results.SUCCESS, state_string=f"from {PIPELINE} #1"
        )
        self.expect_property(PROPERTY_NIX_OUT_PATH, TOPLEVEL)
        self.drain(self.run_step())

    def test_an_unsigned_closure_is_refused_and_not_looked_past(
        self,
    ) -> None:
        """The step does not try an older build.

        An older build of the same reference has the same signature status,
        or a policy that the table no longer has.
        """
        self._setup(
            _PipelineRows.build(
                buildid=641,
                number=1,
                result=results.SUCCESS,
                signed_by=None,
            )
        )
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file(
            "resolve",
            re.compile(
                rf"the newest {re.escape(PIPELINE)} build of "
                rf"'{re.escape(BRANCH)}'.*"
                rf"{re.escape(OWNER_POLICY)}"
            ),
        )
        self.drain(self.run_step())

    def test_no_pipeline_build_at_all_fails_the_step(self) -> None:
        """The log names the reference and the builder to force first.

        Buildbot drops the message of a `BuildStepFailed`, so the step
        writes the reason to its own log.
        """
        self._setup([])
        self.expect_outcome(result=results.FAILURE)
        self.expect_log_file(
            "resolve",
            re.compile(
                rf"no {re.escape(PIPELINE)} build of "
                rf"'{re.escape(BRANCH)}'"
            ),
        )
        self.drain(self.run_step())
