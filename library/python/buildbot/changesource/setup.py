# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-buildbot-changesource",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "The post-receive hook that tells the orchestrator a reference moved."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # The marker is on this package, because `clan_destiny.buildbot` is a
    # namespace that other distributions share.
    package_data={"clan_destiny.buildbot.changesource": ["py.typed"]},
    include_package_data=True,
    entry_points={
        "console_scripts": [
            (
                "clan-destiny-git-changesource="
                "clan_destiny.buildbot.changesource.git:main"
            ),
        ],
    },
)  # pyright: ignore[reportUnusedCallResult]
