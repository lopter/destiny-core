# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The errors that a netstrings session raises."""


class Error(Exception):
    """The base class of all the errors of this package."""


class Closed(Error):
    """The session received bytes after the end of its stream."""


class Overflow(Error):
    """A frame, or the buffer, is larger than the session accepts."""


class InvalidFrame(Error):
    """The bytes are not a netstring, or a frame is not complete.

    After this error, the rest of the stream is not usable.
    """
