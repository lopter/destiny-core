# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Check the policy table at build time."""

import click

from clan_destiny.buildbot.signer import config


@click.command()
@click.pass_obj
def validate_config(cfg: config.Config) -> None:
    """Exit 0 if the configuration is usable. Run from the Nix checkPhase.

    The rules of the rows must be disjoint. Each `policyName`, each key
    name and each key file must be unique. The Nix code does not check
    these rules, thus this command is necessary.

    The command does not check the key files, because no secret is
    deployed in a Nix build. Use `check` on the host.
    """
    for policy in cfg.policies:
        click.echo(
            f"policy {policy.policy_name}: "
            f"key(s) {', '.join(policy.key_names)}, "
            f"rule {policy.ref_rule!r}, "
            f"{len(policy.machines)} machine(s)"
        )
