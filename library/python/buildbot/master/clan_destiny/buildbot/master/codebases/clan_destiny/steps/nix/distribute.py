# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Steps that copy a closure to its zone receiver, add the signatures of
the build host to the copies of the receiver, and add a root for it there.

The `signed` condition controls the three steps, because the receiver
enforces `require-sigs`. The cache status does not control them, because
it describes the store of the builder and not the store of the receiver.

The deploy agent on the receiver adds the signatures and creates the
root, because the builder has no account on the receiver. The ssh key of
those requests can only do `register-root` and `add-signatures`, so it
cannot activate a system.
"""

from collections.abc import Generator
from typing import Any

from buildbot import interfaces
from buildbot.process import buildstep, results
from clan_destiny.deploy_agent import protocol as deploy_protocol
from twisted.internet import defer

from clan_destiny.buildbot.master.codebases.clan_destiny import settings
from clan_destiny.buildbot.master.steps import utils as steps_utils


class Copy(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Copy one machine closure to its zone receiver.

    The step does not use `--no-check-sigs`, so an unsigned closure fails
    here and not on a target. `--substitute-on-destination` makes the
    receiver get paths from its own substituters.

    The step has no silence timeout, because the substitution prints
    nothing and can take hours. `maxTime` is the only limit, because the
    gRPC client sets no deadline and no keepalive.

    Args:
        store: The full `grpc://host:port` URI of the receiver.
    """

    name = "nix-copy"
    # The root registration needs the copied closure.
    haltOnFailure = True
    renderables = ("toplevel", "store")

    def __init__(
        self,
        toplevel: interfaces.IMaybeRenderableType[str],
        store: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.toplevel = steps_utils.rendered(toplevel)
        self.store = steps_utils.rendered(store)
        kwargs.setdefault("timeout", None)
        if "maxTime" not in kwargs:
            kwargs["maxTime"] = settings.current().deploy.copy_max_time_sec
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        # Fail before the copy starts when the receiver does not answer.
        probe = yield self.makeRemoteShellCommand(
            command=["nix", "store", "info", "--store", self.store]
        )
        yield self.runCommand(probe)
        if probe.didFail():
            yield self.addCompleteLog(
                "probe",
                f"{self.store} is unavailable: nix store info failed. The "
                "error of nix is in the stdio log of this step.",
            )
            return results.FAILURE
        cmd = yield self.makeRemoteShellCommand(
            command=[
                "nix",
                "copy",
                "--to",
                self.store,
                "--substitute-on-destination",
                self.toplevel,
            ]
        )
        yield self.runCommand(cmd)
        result: int = cmd.results()
        return result


#: The deploy agent of the build host. The worker module puts it on the
#: `PATH` of the worker, and sets the path of its policy file.
DEPLOY_AGENT = "clan-destiny-deploy-agent"


class AddSignatures(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Add the signatures of the build host to the copies of the receiver
    that have none.

    `nix copy` does not transfer a path that the receiver has. Thus a
    copy that the receiver built, or that a deployment by hand put there,
    keeps no signature, and the receiver refuses each closure that
    contains it.

    The deploy agent of the build host sends the signatures of the whole
    closure over ssh, and the agent of the receiver compares them with its
    own store. It adds only the signatures that verify over its own copy.
    The master does not send the request, because PB refuses a standard
    input longer than 640 KiB.

    `maxTime` limits the one command, thus the read of the closure and the
    request. It is longer than the ssh connect timeout.

    Args:
        machine: The machine of the closure.
        receiver: The ssh host name of the zone receiver, not its
            machine name.
    """

    name = "nix-add-signatures"
    # `RegisterRoot` refuses a closure with an unsigned path.
    haltOnFailure = True
    description = "signing the receiver's copies"
    renderables = (
        "machine",
        "toplevel",
        "receiver",
        "identity",
        "known_hosts",
    )

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        toplevel: interfaces.IMaybeRenderableType[str],
        receiver: interfaces.IMaybeRenderableType[str],
        identity: interfaces.IMaybeRenderableType[str],
        known_hosts: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.toplevel = steps_utils.rendered(toplevel)
        self.receiver = steps_utils.rendered(receiver)
        self.identity = steps_utils.rendered(identity)
        self.known_hosts = steps_utils.rendered(known_hosts)
        if "maxTime" not in kwargs:
            kwargs["maxTime"] = (
                settings.current().deploy.add_signatures_max_time_sec
            )
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        assert self.build is not None
        cmd = yield self.makeRemoteShellCommand(
            command=[
                DEPLOY_AGENT,
                "reconcile-signatures",
                "--machine",
                self.machine,
                "--toplevel",
                self.toplevel,
                "--receiver",
                self.receiver,
                "--identity",
                self.identity,
                "--known-hosts",
                self.known_hosts,
                "--request-id",
                f"buildbot/{self.build.number}/{self.name}-{self.machine}",
            ],
            collectStdout=True,
        )
        yield self.runCommand(cmd)
        if cmd.didFail():
            return results.FAILURE
        try:
            report = deploy_protocol.find_report(cmd.stdout)
        except deploy_protocol.DecodeError as ex:
            raise buildstep.BuildStepFailed(
                f"reconcile-signatures wrote no report: {ex}"
            ) from ex
        if report.repair is not None:
            yield self.addCompleteLog(
                "repair", self._repair(_repair_reason(report))
            )
            self.descriptionDone = "repair by hand"
            return results.FAILURE
        result = results.SUCCESS
        if report.refused:
            yield self.addCompleteLog(
                "refused",
                "".join(
                    f"{refusal.path} {refusal.key_name}: {refusal.reason}\n"
                    for refusal in report.refused
                ),
            )
            result = results.WARNINGS
        if report.unsigned:
            yield self.addCompleteLog(
                "unsigned",
                "The receiver's copy of these paths has no signature by an "
                "integrity key that verifies, and the build host's copy has "
                "none to send:\n"
                + "".join(f"{path}\n" for path in report.unsigned),
            )
            result = results.WARNINGS
        if report.added:
            done = f"added {report.added} signatures"
        elif report.refused or report.unsigned:
            done = "nothing added"
        else:
            done = "nothing to repair"
        if report.unsigned:
            done += f", {len(report.unsigned)} paths unsigned"
        self.descriptionDone = done
        return result

    def _repair(self, reason: str) -> str:
        """Return the command that adds the signatures by hand."""
        build_host = self.getProperty("workername") or "the build host"
        return (
            f"{reason}\n\n"
            f"On {build_host}, as an administrator who can ssh as root to "
            f"{self.receiver}, run:\n\n"
            "  clan-destiny buildbot repair-signatures \\\n"
            f"    --receiver {self.receiver} \\\n"
            f"    --toplevel {self.toplevel}\n\n"
            "then rebuild this build.\n"
        )


def _repair_reason(report: deploy_protocol.ReconcileSignaturesReport) -> str:
    """Return the first line of the `repair` log."""
    if report.repair == deploy_protocol.RepairReason.REQUEST_TOO_LONG:
        return (
            f"The request has {report.entries} entries and "
            f"{report.request_bytes} bytes, longer than the "
            f"{deploy_protocol.MAX_REQUEST_BYTES} bytes that the deploy "
            "agent reads."
        )
    return (
        "The deploy agent of the receiver refused add-signatures: the "
        "forced command of the key does not allow it."
    )


class RegisterRoot(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Add a root for a copied closure on its zone receiver.

    The temporary roots of `nix copy` end with its daemon connection.
    Thus the next garbage collection on the receiver deletes an unrooted
    closure, and harmonia then no longer serves it.

    The receiver keeps the newest few closures of each machine. The
    agent checks the closure against the keys of the named machine, not
    the keys of the receiver host.

    `maxTime` limits the request. It is longer than the ssh connect
    timeout, so an unreachable receiver gives the error of ssh.

    Args:
        machine: The machine of the closure.
        receiver: The ssh host name of the zone receiver, not its
            machine name.
    """

    name = "nix-register-root"
    # The receiver can collect an unrooted closure before the
    # deployment gets it, so the build stops before the trigger.
    haltOnFailure = True
    description = "pinning"
    renderables = (
        "machine",
        "toplevel",
        "receiver",
        "identity",
        "known_hosts",
    )

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        toplevel: interfaces.IMaybeRenderableType[str],
        receiver: interfaces.IMaybeRenderableType[str],
        identity: interfaces.IMaybeRenderableType[str],
        known_hosts: interfaces.IMaybeRenderableType[str],
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.toplevel = steps_utils.rendered(toplevel)
        self.receiver = steps_utils.rendered(receiver)
        self.identity = steps_utils.rendered(identity)
        self.known_hosts = steps_utils.rendered(known_hosts)
        if "maxTime" not in kwargs:
            kwargs["maxTime"] = (
                settings.current().deploy.register_root_max_time_sec
            )
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        assert self.build is not None
        # A receiver serves several machines, so the identifier contains
        # the machine.
        request = deploy_protocol.RegisterRootRequest(
            machine=self.machine,
            toplevel=self.toplevel,
            request_id=(
                f"buildbot/{self.build.number}/{self.name}-{self.machine}"
            ),
        )
        cmd = yield self.makeRemoteShellCommand(
            command=steps_utils.ssh_command(
                self.receiver,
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
                f"the deploy agent did not confirm {request.op}: {ex}"
            ) from ex
        # Check the type. The reply to another operation contains another
        # number, for example a boot menu entry.
        if not isinstance(result, deploy_protocol.RegisterRootResult):
            yield self.addCompleteLog("agent", result.to_line())
            raise buildstep.BuildStepFailed(
                f"the deploy agent answered {result.op}, which does not "
                f"confirm {request.op}"
            )
        yield self.addCompleteLog("agent", result.to_line())
        self.descriptionDone = f"pinned {self.machine} as {result.root}"
        return results.SUCCESS
