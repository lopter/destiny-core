# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Steps that copy a closure to its zone receiver and add a root for it
there.

The `signed` condition controls both steps, because the receiver
enforces `require-sigs`. The cache status does not control them, because
it describes the store of the builder and not the store of the receiver.

The deploy agent on the receiver creates the root, because the builder
has no account on the receiver. The ssh key of that request can only do
`register-root`, so it cannot activate a system.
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
        # The client plugin does not register `grpc://` when the
        # libnixstore soversion does not match, and nix then reports an
        # unknown store scheme. The probe gives a clear error.
        probe = yield self.makeRemoteShellCommand(
            command=["nix", "store", "info", "--store", self.store]
        )
        yield self.runCommand(probe)
        if probe.didFail():
            yield self.addCompleteLog(
                "probe",
                f"{self.store} is unavailable. The nix-grpc-store client "
                "plugin and nix.package must match on this host and on the "
                "receiver.",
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
