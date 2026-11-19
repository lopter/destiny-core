# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Fill the placeholders of a template, for text that has braces and `$`."""

from collections.abc import Mapping


def all(template: str, values: Mapping[str, str]) -> str:
    """Replace each `@name@` in the template with the value of `name`.

    The function exists for templates of languages that use braces and
    `${}`, for example Nix. An f-string and `str.format` need each brace of
    the template doubled, and `string.Template` reads `${name}` as one of
    its own placeholders. Here only `@name@` has a meaning.

    A value of more than one line keeps the indentation of the line of its
    placeholder. The result has no newline at its end.

    A placeholder with no value in `values` stays in the result, and so
    does the text of a misspelled placeholder. The function does not detect
    either case, and does not check that each value is used.
    """
    lines = []
    for line in template.splitlines():
        indent = line[: len(line) - len(line.lstrip())]
        for name, value in values.items():
            indented = value.replace("\n", "\n" + indent)
            line = line.replace(f"@{name}@", indented)
        lines.append(line)
    return "\n".join(lines)
