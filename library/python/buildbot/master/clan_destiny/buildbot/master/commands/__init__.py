# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The commands of the master package.

`validate-config` checks the rendered settings in the Nix build.
`check-agents` checks the keys of the deploy agents during a key
rotation.
"""

import click

from . import check_agents, validate_config


@click.group()
def main() -> None:
    """Check the configuration of the buildbot master."""


main.add_command(validate_config.validate_config)
main.add_command(check_agents.check_agents)
