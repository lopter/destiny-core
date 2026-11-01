# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Property, builder and scheduler names for the clan steps."""

PROPERTY_MACHINE = "clan_machine"
PROPERTY_ZONE = "clan_zone"
PROPERTY_GATE_OK = "clan_gate_ok"
PROPERTY_GATE_REPORT = "clan_gate_report"
#: The reason why the vars gate did not run, or None if it ran.
PROPERTY_GATE_ERROR = "clan_gate_error"
#: The number of the pipeline build that started the deployment. The
#: deployment uses it to find a newer pipeline build of the same machine.
PROPERTY_SOURCE_BUILD = "clan_source_build"
#: Values from the deploy agent reply. See
#: `clan_destiny.deploy_agent.protocol.DeployResult`.
PROPERTY_GENERATION = "clan_generation"
PROPERTY_LABEL = "clan_label"
PROPERTY_ONLINE = "clan_online"

BUILDER_BUILD_PREFIX = "build-"
BUILDER_DEPLOY_PREFIX = "deploy-"
#: A triggerable scheduler has the name of its one builder with this
#: prefix.
SCHEDULER_TRIGGER_PREFIX = "trigger-"
