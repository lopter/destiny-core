# Copyright (C) 2017 Louis Opter <louis@opter.org>
# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import contextlib
import locale

from decimal import Decimal, Decimal as D
from typing import (
    Generator,
    Tuple,
)

from .exceptions import LocaleError


def validate(value: str) -> None:
    """Raise :class:`LocaleError` if the given locale isn't known or valid.

    :returns: value itself.
    """

    if value is None:
        ex = "Please configure a locale, learn how in the README file."
        raise LocaleError(ex)
    if not isinstance(value, str) or value.count(".") != 1:
        ex = "Malformed locale: {} (expected something like lang.encoding)."
        raise LocaleError(ex.format(value))

    return value


@contextlib.contextmanager
def _override(categories: Tuple[int], loc: str) -> Generator[None, None, None]:
    saves = [locale.setlocale(c, loc) for c in categories]
    yield
    for i, c in enumerate(categories):
        locale.setlocale(c, saves[i])


def parse_amount(value: str, loc: str) -> Decimal:
    """Parse the given amount of money according to the given locale.

    .. note:: This function isn't thread-safe.
    """

    with _override((locale.LC_NUMERIC, locale.LC_MONETARY), loc):
        lconv = locale.localeconv()
        value = value.replace(lconv["currency_symbol"], "")
        return D(locale.delocalize(value))
