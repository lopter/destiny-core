# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools


_ = setuptools.setup(
    name="monfree",
    version="1.0.0",
    author="Louis Opter",
    author_email="louis@opter.org",
    packages=setuptools.find_namespace_packages(),
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "monfree = monfree:main",
        ],
    },
)
