# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

with open("README.rst") as fp:
    long_description = fp.read()

_ = setuptools.setup(
    name="lightsc",
    version="1.0.0",
    description="A client to interact with lightsd",
    long_description=long_description,
    long_description_content_type="text/x-rst",
    author="Louis Opter",
    author_email="louis@opter.org",
    url="https://www.lightsd.io/",
    license="GPL-3.0-only",
    packages=setuptools.find_namespace_packages(exclude=["tests", "tests.*"]),
    package_data={"lightsc": ["py.typed"]},
    include_package_data=True,
    python_requires=">=3.11",
)
