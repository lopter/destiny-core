# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools


setuptools.setup(
    name="qemu-backup-hooks",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "clan-destiny-backups hooks to snapshot a QEMU VM disk for a "
        "consistent rsync backup."
    ),
    packages=setuptools.find_namespace_packages(),
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "clan-destiny-qemu-backup-hooks="
            "clan_destiny.qemu_backup_hooks.cli:main",
        ]
    },
)  # pyright: ignore[reportUnusedCallResult]
