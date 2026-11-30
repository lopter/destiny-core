# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Access of AI agent sessions to clan-destiny."""

import click

from . import ssh_ca


@click.group(name="ai-agents", help="Access of AI agents to clan-destiny")
def ai_agents() -> None:
    pass


ai_agents.add_command(ssh_ca.ssh_ca)
