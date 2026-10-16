# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

_ = setuptools.setup(
    name="andon",
    version="0.0.1",
    description="Show the state of an API on a light bulb",
    author="Louis Opter",
    author_email="louis@opter.org",
    license="GPL-3.0-only",
    packages=setuptools.find_namespace_packages(exclude=["tests", "tests.*"]),
    include_package_data=True,
    python_requires=">=3.11",
    entry_points={
        "console_scripts": [
            "andon = andon.cli:main",
        ],
    },
)
