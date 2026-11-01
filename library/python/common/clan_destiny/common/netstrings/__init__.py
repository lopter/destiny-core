# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Encode and decode netstrings (<https://cr.yp.to/proto/netstrings.txt>).

A frame is `<length>:<payload>,`, and the length has no leading zero.
This package does no I/O.
"""

from . import decode, encode, errors

__all__ = [
    "decode",
    "encode",
    "errors",
]
