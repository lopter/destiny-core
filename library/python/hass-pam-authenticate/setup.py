# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools


setuptools.setup(
    name="hass-pam-authenticate",
    version="1.0.0-rc.1",
    author="Louis Opter",
    author_email="louis@opter.org",
    # Without `include`, the search also finds `tests`, and each package
    # in one environment installs its own `tests` package.
    packages=setuptools.find_namespace_packages(
        include=["hass_pam_authenticate*"]
    ),
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "hass-pam-authenticate = hass_pam_authenticate:main",
        ],
    },
)
