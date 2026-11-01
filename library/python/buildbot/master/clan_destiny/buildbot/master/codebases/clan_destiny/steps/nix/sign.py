# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The step that asks the signer to sign a machine closure.

The step sends the reference, the machine and the path over ssh to the
signer, on its own host. The signer resolves the reference, selects the
policy, and signs only a path that the evaluator recorded. Thus the step
sends no key, store, record or commit.

The command holds the sleep lock of the build host, because the signer
connects back to that host while the command waits. The step cannot
connect from `run`: `BuildStep.run` runs in the master process, and the
key is on the build host.

The step signs a closure also when it was in the cache, because an
older closure can lack a signature that this fleet accepts. A second
signature of the same key is harmless.

The step skips, with a log, a machine that the signing policy of the
reference does not cover. Every other refusal of the signer is a
failure. When a push moves the reference during the build, the signer
refuses.
"""

import json
from collections.abc import Generator
from typing import Any

from buildbot import interfaces
from buildbot.process import buildstep, results
from clan_destiny.buildbot.common import wire
from clan_destiny.buildbot.common.protocol import signer as signer_protocol
from twisted.internet import defer

from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_SIGNED_BY as PROPERTY_NIX_SIGNED_BY,
)
from clan_destiny.buildbot.master.steps import utils as steps_utils


class Sign(steps_utils.SleepLockedShellMixin, buildstep.BuildStep):
    """Ask the signer to sign one machine toplevel.

    The step gives SKIPPED, with a log, if the signing policy of the
    build does not cover the machine.
    """

    name = "nix-sign"
    # A refusal halts the build. SKIPPED never halts a build.
    haltOnFailure = True
    description = "signing"
    descriptionDone = "signed"
    renderables = (
        "machine",
        "toplevel",
        "signer_host",
        "signer_user",
        "identity",
        "known_hosts",
        "ref",
        "policy",
        "in_policy",
    )

    def __init__(
        self,
        machine: interfaces.IMaybeRenderableType[str],
        toplevel: interfaces.IMaybeRenderableType[str],
        signer_host: interfaces.IMaybeRenderableType[str],
        signer_user: interfaces.IMaybeRenderableType[str],
        identity: interfaces.IMaybeRenderableType[str],
        known_hosts: interfaces.IMaybeRenderableType[str],
        ref: interfaces.IMaybeRenderableType[str],
        policy: interfaces.IMaybeRenderableType[str],
        in_policy: interfaces.IMaybeRenderableType[bool],
        **kwargs: Any,
    ) -> None:
        self.machine = steps_utils.rendered(machine)
        self.toplevel = steps_utils.rendered(toplevel)
        self.signer_host = steps_utils.rendered(signer_host)
        self.signer_user = steps_utils.rendered(signer_user)
        self.identity = steps_utils.rendered(identity)
        self.known_hosts = steps_utils.rendered(known_hosts)
        self.ref = steps_utils.rendered(ref)
        #: The name of the signing policy of the build, for the log.
        self.policy = steps_utils.rendered(policy)
        #: True if that policy covers this machine.
        self.in_policy = steps_utils.rendered(in_policy)
        kwargs = self.setupShellMixin(kwargs)
        steps_utils.SleepLockedShellMixin.__init__(self)
        buildstep.BuildStep.__init__(self, **kwargs)

    @defer.inlineCallbacks
    def run(self) -> Generator[defer.Deferred[Any], Any, int]:
        if not self.in_policy:
            yield self.addCompleteLog(
                "policy",
                f"{self.ref} belongs to the signing policy "
                f"{self.policy}, which does not cover {self.machine}.\n"
                "This machine was evaluated and built, and is not "
                "signed, copied or deployed from this reference.\n"
                "That is the scope of the policy and not a failure; a "
                "reference whose policy does cover it signs it.",
            )
            self.descriptionDone = f"{self.policy} does not cover this"
            return results.SKIPPED
        request = signer_protocol.SignRequest(
            op=signer_protocol.Operation.SIGN,
            ref=self.ref,
            machine=self.machine,
            toplevel=self.toplevel,
        )
        cmd = yield self.makeRemoteShellCommand(
            command=steps_utils.ssh_command(
                self.signer_host,
                identity=self.identity,
                known_hosts=self.known_hosts,
                user=self.signer_user,
            ),
            initialStdin=request.to_line().decode("utf-8"),
            collectStdout=True,
        )
        yield self.runCommand(cmd)
        try:
            message = signer_protocol.decode_response(
                cmd.stdout.strip().encode("utf-8")
            )
        except (wire.DecodeError, ValueError, json.JSONDecodeError) as ex:
            # ssh did not reach the signer, or the signer stopped before
            # it answered. The ssh errors are in the step log.
            raise buildstep.BuildStepFailed(
                f"the signer did not answer (exit {cmd.rc}); see the "
                f"step log: {ex}"
            ) from ex
        if isinstance(message, signer_protocol.Failure):
            yield self.addCompleteLog("refusal", message.error)
            raise buildstep.BuildStepFailed(
                f"the signer refused: {message.error}"
            )
        if cmd.didFail():
            # Do not trust a success answer with a failed exit status.
            # The later steps trust the property that this step sets.
            raise buildstep.BuildStepFailed(
                f"the signer answered sign-done and exited {cmd.rc}"
            )
        # Keep all the key names, because a key rotation gives two
        # signatures. The later steps only check that the property is set.
        self.setProperty(
            PROPERTY_NIX_SIGNED_BY, list(message.key_names), self.name
        )
        signed_by = ", ".join(message.key_names)
        self.descriptionDone = f"signed by {signed_by} at {message.commit[:12]}"
        return results.SUCCESS


def signed(step: buildstep.BuildStep) -> bool:
    """Return True if the sign step signed the closure.

    The copy, the root registration and the deploy trigger use this
    function as `doStepIf`.
    """
    return step.getProperty(PROPERTY_NIX_SIGNED_BY, None) is not None
