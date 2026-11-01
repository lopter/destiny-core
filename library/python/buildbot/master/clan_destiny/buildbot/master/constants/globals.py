# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Constants of the master that do not change between deployments."""

import datetime

#: The age at which the janitor deletes logs. Nothing else prunes the
#: `logs` and `logchunks` tables, which are most of the database.
LOG_HORIZON = datetime.timedelta(weeks=4)

#: The lifetime of the session cookie. The buildbot default is one week.
#: Logout does not revoke the signed token, so a stolen token stays valid.
COOKIE_EXPIRATION = datetime.timedelta(hours=1)

#: The lock that the evaluation step holds exclusively. It prevents two
#: evaluations on the evaluator host if a second worker gets the builder.
LOCK_EVAL = "nix-eval"
