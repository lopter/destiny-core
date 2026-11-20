# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The `sshd-agent` that `test_sshd_agent_end_to_end` gives to sshd as the
forced command. The path health check always passes, thus the test does not
depend on `zfs`, `findmnt` or the mounts of the host.
"""

from pathlib import Path

from clan_destiny.backups import utils
from clan_destiny.backups.__main__ import main
from clan_destiny.backups.sshd_agent import command


def _healthy(path: Path) -> utils.PathHealth:
    return utils.PathHealth.OK


command._check_path_health = _healthy
main()
