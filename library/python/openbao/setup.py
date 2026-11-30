# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="clan-destiny-openbao",
    version="0.0.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    description=(
        "The OpenBao client that the clan-destiny programs share, and the "
        "pytest fixture that starts a development server for their tests."
    ),
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(include=["clan_destiny*"]),
    # Without the marker, a strict mypy run of a consumer does not analyse
    # this package.
    package_data={"clan_destiny.openbao": ["py.typed"]},
    include_package_data=True,
)  # pyright: ignore[reportUnusedCallResult]
