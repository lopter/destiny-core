# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-buildbot-signer",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "Which key a reference may be signed with, and the forced "
        "commands that sign with it."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Put the marker in this package, not in `clan_destiny.buildbot`. That
    # directory is shared, and two markers there collide in site-packages.
    package_data={"clan_destiny.buildbot.signer": ["py.typed"]},
    include_package_data=True,
    entry_points={
        "console_scripts": [
            # The signer, on the host that holds the keys.
            "clan-destiny-signer=clan_destiny.buildbot.signer.commands:main",
            # The forced command on the build host. It is a separate entry
            # point, because the build host must not have the signing policy.
            (
                "clan-destiny-signer-store="
                "clan_destiny.buildbot.signer.commands.store:main"
            ),
        ],
    },
)  # pyright: ignore[reportUnusedCallResult]
