# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only


class LightsError(Exception):
    pass


class LightsClientError(LightsError):
    pass


class LightsClientTimeoutError(LightsClientError):
    pass
