# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Code that the buildbot master and the CI services share.

This package does not import buildbot or a service. It contains the socket
protocols, the resolution of references, the record store and the peer
credentials.
"""
