# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

setuptools.setup(
    name="acl-watcher",
    version="1.0.0-rc.1",
    description=(
        "Watch for changes in a list of directories and adjust ownership "
        "and permissions of new files"
    ),
    author="Louis Opter",
    author_email="louis@opter.org",
    packages=setuptools.find_namespace_packages(),
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "acl-watcher = acl_watcher.__main__:main",
            "watchman-wait = acl_watcher.watchman_wait:main",
        ],
    },
)
