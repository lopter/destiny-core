# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The pipeline factory of one machine: build, sign, copy, add the
signatures of the build host to the copies of the receiver, add a root,
and trigger the deployment.

A step that makes an input of the next step halts the build when it
fails. The step that drops the out-links and the vars verdict step
always run.
"""

from buildbot import interfaces
from buildbot.process import factory, properties
from buildbot.steps import trigger

from clan_destiny.buildbot.master.codebases.clan_destiny import (
    settings,
    tables,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.steps import (
    clan as steps_clan,
)
from clan_destiny.buildbot.master.codebases.clan_destiny.steps import (
    nix as clan_destiny_steps_nix,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_GATE_OK as PROPERTY_CLAN_GATE_OK,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_MACHINE as PROPERTY_CLAN_MACHINE,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_SOURCE_BUILD as PROPERTY_CLAN_SOURCE_BUILD,
)
from clan_destiny.buildbot.master.constants.clan import (
    PROPERTY_ZONE as PROPERTY_CLAN_ZONE,
)
from clan_destiny.buildbot.master.constants.master import (
    PROPERTY_EVALUATING_GENERATION as PROPERTY_MASTER_EVALUATING_GENERATION,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_COMMIT as PROPERTY_NIX_COMMIT,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_DRV_PATH as PROPERTY_NIX_DRV_PATH,
)
from clan_destiny.buildbot.master.constants.nix import (
    PROPERTY_OUT_PATH as PROPERTY_NIX_OUT_PATH,
)
from clan_destiny.buildbot.master.steps import nix as steps_nix

from . import eval


def _codebase() -> settings.CodebaseSettings:
    """Return the settings of this codebase."""
    return settings.current()


#: Relative to the work directory of the shell steps. The links keep the
#: outputs from the garbage collector between the build and the copy.
#: `nix build` creates the directory.
OUT_LINK_DIR = "out-links"
OUT_LINK = f"{OUT_LINK_DIR}/result"

#: The silence timeout and the maximum time of the sign step, because
#: the signer prints nothing until it answers. `clan-signer.nix` asserts
#: that the work of the signer stays below this value, so the refusal of
#: the signer arrives first.
SIGN_DEADLINE_SEC = 1200


def initialize(
    *,
    machine: str,
    entry: tables.Machine,
    deploy_scheduler: str,
) -> factory.BuildFactory:
    zone = tables.Ownership.zone_of(machine)
    toplevel = properties.Property(PROPERTY_NIX_OUT_PATH)

    build = factory.BuildFactory()
    build.addStep(
        steps_nix.Build(
            drv_path=properties.Property(PROPERTY_NIX_DRV_PATH),
            out_link=OUT_LINK,
        )
    )
    build.addStep(
        clan_destiny_steps_nix.Sign(
            machine=machine,
            toplevel=toplevel,
            signer_host=_codebase().signer.host,
            signer_user=_codebase().signer.user,
            identity=str(_codebase().signer.identity_path),
            known_hosts=str(_codebase().signer.known_hosts_path),
            ref=eval.ref(),
            policy=policy_name_of(),
            in_policy=covers(machine),
            timeout=SIGN_DEADLINE_SEC,
            maxTime=SIGN_DEADLINE_SEC,
        )
    )
    build.addStep(
        clan_destiny_steps_nix.Copy(
            toplevel=toplevel,
            store=zone.store,
            doStepIf=clan_destiny_steps_nix.signed,
        )
    )
    # The receiver is a machine name. ssh connects to the host name that the
    # `known_hosts` file has for it.
    receiver = tables.Ownership.target_of(zone.receiver)
    build.addStep(
        clan_destiny_steps_nix.AddSignatures(
            machine=machine,
            toplevel=toplevel,
            receiver=receiver,
            identity=str(_codebase().deploy.worker.identity_path),
            known_hosts=str(_codebase().deploy.worker.known_hosts_path),
            doStepIf=clan_destiny_steps_nix.signed,
        )
    )
    build.addStep(
        clan_destiny_steps_nix.RegisterRoot(
            machine=machine,
            toplevel=toplevel,
            receiver=receiver,
            identity=str(_codebase().deploy.worker.identity_path),
            known_hosts=str(_codebase().deploy.worker.known_hosts_path),
            doStepIf=clan_destiny_steps_nix.signed,
        )
    )
    build.addStep(steps_nix.DropOutLinks(out_link_dir=OUT_LINK_DIR))
    build.addStep(steps_clan.VarsVerdict())
    build.addStep(
        deploy_trigger(
            machine=machine,
            zone=entry.zone_name,
            scheduler=deploy_scheduler,
            toplevel=toplevel,
        )
    )
    return build


def covers(machine: str) -> interfaces.IRenderableType[bool]:
    """Return a renderable that is True if the signing policy of the
    build covers `machine`.

    It reads the policy table of the orchestrator. The signer checks its
    own copy of the table, so this value is not a security check.
    """

    @properties.renderer
    def render(props: properties.Properties) -> bool:
        return machine in policy_for(props).machines

    return render


def policy_name_of() -> interfaces.IRenderableType[str]:
    """Return a renderable of the name of the signing policy of the
    build."""

    @properties.renderer
    def render(props: properties.Properties) -> str:
        return policy_for(props).name

    return render


def policy_for(props: properties.Properties) -> tables.SigningPolicy:
    """Return the signing policy for the `branch` property of the build.

    The `branch` property is a full reference name. The function does
    not add a prefix to it.

    Raises:
        tables.Error: No policy matches the reference. The schedulers do
            not make such a build. A default would select a signing key
            for a reference that nobody authorised.
    """
    branch = str(props.getProperty("branch") or "")
    selected = tables.SigningPolicies.select(branch)
    if selected is None:
        raise tables.Error(
            f"the reference {branch!r} of this build belongs to no signing "
            "policy, so there is no signer that may sign it; it reached "
            "a builder through neither the push scheduler nor a force "
            "scheduler"
        )
    return selected


def deploy_trigger(
    *,
    machine: str,
    zone: str,
    scheduler: str,
    toplevel: interfaces.IMaybeRenderableType[str],
) -> trigger.Trigger:
    """Return the step that triggers the deployment of this machine.

    The trigger runs only if the closure is signed. The vars verdict does
    not control it: the deploy step skips on stale vars, and its build
    shows why.

    The trigger does not wait for the deployment. It does not update the
    source stamp, so the deployment uses the commit of this build.
    """
    return trigger.Trigger(
        schedulerNames=[scheduler],
        waitForFinish=False,
        updateSourceStamp=False,
        doStepIf=clan_destiny_steps_nix.signed,
        set_properties={
            PROPERTY_CLAN_MACHINE: machine,
            PROPERTY_CLAN_ZONE: zone,
            PROPERTY_NIX_OUT_PATH: toplevel,
            PROPERTY_NIX_COMMIT: properties.Property(PROPERTY_NIX_COMMIT),
            PROPERTY_CLAN_GATE_OK: properties.Property(PROPERTY_CLAN_GATE_OK),
            PROPERTY_MASTER_EVALUATING_GENERATION: properties.Property(
                PROPERTY_MASTER_EVALUATING_GENERATION
            ),
            # The deploy step uses this to find a newer pipeline build.
            PROPERTY_CLAN_SOURCE_BUILD: properties.Property("buildnumber"),
        },
    )
