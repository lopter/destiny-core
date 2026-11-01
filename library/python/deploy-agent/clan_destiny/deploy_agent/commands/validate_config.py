# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `validate-config` command, which checks the policy file at build time."""

from collections.abc import Iterable

import click

from clan_destiny.deploy_agent import config


@click.command()
@click.pass_obj
def validate_config(cfg: config.Config) -> None:
    """Exit 0 if the policy is usable. Run from the Nix checkPhase."""
    click.echo(
        f"machine {cfg.machine}: accepts {_policies(cfg.accepted_keys)}; "
        f"{len(cfg.zone_machines)} zone machine(s)"
    )
    # Show each row. Otherwise, a wrong row shows only when the agent
    # refuses a root.
    for machine, keys in sorted(cfg.zone_machines.items()):
        click.echo(f"  roots for {machine}: {_policies(keys)}")


def _policies(accepted_keys: Iterable[config.AcceptedKey]) -> str:
    return ", ".join(sorted({key.policy_name for key in accepted_keys}))
