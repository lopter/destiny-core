# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools


setuptools.setup(
    name="toolbelt",
    version="1.0.0-rc.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    packages=setuptools.find_namespace_packages(),
    include_package_data=True,
    package_data={
        "toolbelt.vault_policies": ["*.hcl"],
    },
    entry_points={
        "console_scripts": [
            "clan-destiny = toolbelt:main",
        ],
    },
)
