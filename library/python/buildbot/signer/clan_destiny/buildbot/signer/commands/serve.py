# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The forced command that sshd runs for the ssh key of the build host."""

import logging
import sys

import click

from clan_destiny.buildbot.signer import config
from clan_destiny.buildbot.signer import serve as signer_serve


@click.command()
@click.pass_obj
def serve(cfg: config.Config) -> None:
    """Read one sign request from standard input and answer it.

    sshd runs this one time for each session. A request for a policy with
    a missing key file is refused, and the other policies continue to
    sign.
    """
    signer_serve.setup_logging(logging.StreamHandler(sys.stderr))
    sys.exit(signer_serve.handle(cfg, sys.stdin.buffer, sys.stdout.buffer))
