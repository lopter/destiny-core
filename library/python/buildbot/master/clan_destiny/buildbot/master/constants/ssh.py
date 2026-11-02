# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Constants for the ssh commands of the steps.

The names have no technology prefix. Import them with `as` and add the
prefix, for example `SSH_CONNECT_TIMEOUT_SEC`.
"""

#: The `ConnectTimeout` of each ssh command. A step that runs ssh must
#: have a longer `maxTime`, so that the error of ssh arrives first.
CONNECT_TIMEOUT_SEC = 10
