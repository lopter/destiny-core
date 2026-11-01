# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-deploy-agent",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description="Prove where a system closure came from, then activate it.",
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Without the marker, a strict mypy run of a consumer does not analyse
    # this package. Do not put the marker in `clan_destiny`, because it is
    # a namespace that several packages share.
    package_data={"clan_destiny.deploy_agent": ["py.typed"]},
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "clan-destiny-deploy-agent=clan_destiny.deploy_agent:main",
        ],
    },
)  # pyright: ignore[reportUnusedCallResult]
