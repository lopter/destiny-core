# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-buildbot-master",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "The orchestrator's configuration for the clan-destiny fleet: its "
        "builders, schedulers, workers and custom steps."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Without the marker, a strict mypy run of a consumer does not analyse
    # this package. Do not put the marker in the `clan_destiny.buildbot`
    # namespace, or the files of two packages collide.
    package_data={"clan_destiny.buildbot.master": ["py.typed"]},
    include_package_data=True,
    entry_points={
        "console_scripts": [
            (
                "clan-destiny-buildbot-master="
                "clan_destiny.buildbot.master.commands:main"
            ),
        ],
    },
)  # pyright: ignore[reportUnusedCallResult]
