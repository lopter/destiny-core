# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Constants for change delivery."""

#: The PB login of the gitolite hook. All repositories use this one user.
PB_USER = "gitolite"

#: The time to collect the changes of one push. Each reference update is
#: one change.
TREE_STABLE_TIMER_SEC = 10
