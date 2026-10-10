# Copyright (C) 2017 Louis Opter <louis@opter.org>
# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import setuptools

version = "0.0.1"

with open('README.rst') as f:
    long_description = f.read()

setuptools.setup(
    name='ofxstatement-common',
    version=version,
    author="Louis Opter",
    author_email="louis@opter.org",
    url="https://github.com/lopter/ofxstatement-common",
    description=("Common types and functions for ofxstatement plugins"),
    long_description=long_description,
    license="GPLv3",
    keywords=["ofx", "banking", "statement", "plugin"],
    classifiers=[
        'Development Status :: 3 - Alpha',
        'Programming Language :: Python :: 3.6',
        'Natural Language :: English',
        'Topic :: Office/Business :: Financial :: Accounting',
        'Topic :: Utilities',
        'Environment :: Console',
        'Operating System :: OS Independent',
        'License :: OSI Approved :: GNU General Public License v3'],
    packages=setuptools.find_namespace_packages("src"),
    package_dir={"": "src"},
    entry_points={},
    install_requires=[
        'ofxstatement',
    ],
    extras_require={
        "dev": [
            "flake8",
            "mypy-lang",
            "typed-ast",
            "ipython",
            "pdbpp",
            "pep8",
        ]
    },
    include_package_data=True,
    zip_safe=True
)
