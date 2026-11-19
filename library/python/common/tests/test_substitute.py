# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the substitution of the placeholders of a template."""

from typing import NamedTuple

import pytest

from clan_destiny.common import substitute


class Case(NamedTuple):
    template: str
    values: dict[str, str]
    expected: str


_CASES: dict[str, Case] = {
    "one-placeholder": Case(
        template="a = @x@;",
        values={"x": "1"},
        expected="a = 1;",
    ),
    "same-placeholder-twice": Case(
        template="@x@ @x@",
        values={"x": "1"},
        expected="1 1",
    ),
    "braces-and-dollar-are-text": Case(
        template="f = { a = ${b}; @x@ };",
        values={"x": "c = 1;"},
        expected="f = { a = ${b}; c = 1; };",
    ),
    "multi-line-value-keeps-the-indentation": Case(
        template="l = [\n  @x@\n];",
        values={"x": "a\nb"},
        expected="l = [\n  a\n  b\n];",
    ),
    "multi-line-value-after-text-uses-the-indentation-of-the-line": Case(
        template='  f "@x@";',
        values={"x": "a\nb"},
        expected='  f "a\n  b";',
    ),
    "no-newline-at-the-end": Case(
        template="a\n@x@\n",
        values={"x": "1"},
        expected="a\n1",
    ),
    "unused-value": Case(
        template="a",
        values={"x": "1"},
        expected="a",
    ),
    "missing-value-stays-in-the-result": Case(
        template="a = @x@;",
        values={},
        expected="a = @x@;",
    ),
    "misspelled-placeholder-stays-in-the-result": Case(
        template="a = @xx@;",
        values={"x": "1"},
        expected="a = @xx@;",
    ),
}


@pytest.mark.parametrize(
    "template, values, expected",
    tuple(_CASES.values()),
    ids=tuple(_CASES),
)
def test_substitute_all(
    template: str, values: dict[str, str], expected: str
) -> None:
    assert substitute.all(template, values=values) == expected
