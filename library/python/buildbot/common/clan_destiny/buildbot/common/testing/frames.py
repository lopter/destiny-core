# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Decode the netstrings that a handler wrote."""

from clan_destiny.common import netstrings


def frames(raw: bytes) -> list[bytes]:
    """Return the payload of each frame in `raw`.

    Raises:
        netstrings.errors.InvalidFrame: `raw` is not a sequence of complete
            netstrings.
    """
    session = netstrings.decode.Session()
    session.recv(raw)
    session.close()
    return list(session.decode_all())
