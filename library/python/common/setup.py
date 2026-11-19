# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-common",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "Helpers shared by the clan-destiny services: the systemd socket "
        "server, the netstrings framing and the template substitution."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Without the marker, a strict mypy run of a consumer does not analyse
    # this package.
    package_data={"clan_destiny.common": ["py.typed"]},
    include_package_data=True,
)  # pyright: ignore[reportUnusedCallResult]
