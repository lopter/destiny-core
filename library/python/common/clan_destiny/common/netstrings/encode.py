# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Encode netstrings.

These functions do not limit the size of a payload. The sender must keep
each message in the limit of the receiver.
"""

from collections.abc import Iterable, Iterator


def one(payload: bytes) -> bytes:
    """Encode one payload as `<length>:<payload>,`."""
    return b"%d:%s," % (len(payload), payload)


def all(payloads: Iterable[bytes]) -> Iterator[bytes]:
    """Encode each payload, and yield each frame."""
    for payload in payloads:
        yield one(payload)
