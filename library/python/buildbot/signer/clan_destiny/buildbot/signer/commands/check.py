# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Report the policies that cannot sign on this host."""

import click

from clan_destiny.buildbot.signer import config


@click.command()
@click.pass_obj
def check(cfg: config.Config) -> None:
    """Exit 0 if the key files of each policy are readable here.

    Run this as the account of the signer, after a deployment or a
    revocation. No service on this host reports a missing key. The Nix
    build does not run this check, because no secret is deployed there.
    """
    disabled = cfg.check_keys()
    for policy in cfg.policies:
        state = policy.unusable or "usable"
        click.echo(f"policy {policy.policy_name}: {state}")
    if disabled:
        raise click.ClickException(
            f"{len(disabled)} signing policy(ies) cannot sign on this "
            f"host: {', '.join(row.policy_name for row in disabled)}"
        )
