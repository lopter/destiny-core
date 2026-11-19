# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-buildbot-evaluator",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "What a commit means for a machine: the evaluation service, its "
        "socket, and the client a build step runs."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Do not put the marker in `clan_destiny.buildbot`. That namespace is
    # shared, and two packages that install the same file collide.
    package_data={
        "clan_destiny.buildbot.evaluator": ["py.typed", "select.nix.in"]
    },
    include_package_data=True,
    entry_points={
        "console_scripts": [
            (
                "clan-destiny-evaluator="
                "clan_destiny.buildbot.evaluator.commands:main"
            ),
            # A separate program, because the group above requires
            # `--config`. The client runs without the configuration.
            (
                "clan-destiny-eval-jobs="
                "clan_destiny.buildbot.evaluator.commands.eval_jobs:main"
            ),
        ],
    },
)  # pyright: ignore[reportUnusedCallResult]
