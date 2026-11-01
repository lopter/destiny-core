# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The signer and its store command for the build host.

`clan-destiny-signer` runs on the host that holds the keys, as the forced
command of an ssh key of the build host. `clan-destiny-signer-store` runs
on the build host, as the forced command of the ssh key of the signer.
"""
