# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-buildbot-common",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "What the orchestrator, the evaluator and the signer answer the "
        "same question with: the socket protocols, the reference "
        "resolution, the record store and the peer credentials."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Without the marker, a strict mypy run of a consumer does not analyse
    # this package. Do not put the marker in the `clan_destiny.buildbot`
    # namespace, or the files of two packages collide.
    package_data={"clan_destiny.buildbot.common": ["py.typed"]},
    include_package_data=True,
)  # pyright: ignore[reportUnusedCallResult]
