# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the response framing in `client._dispatch_responses`.

lightsd writes its responses back-to-back with no delimiter and a read can
stop anywhere, so the parser has to tell "one response ended here" from "this
response is not finished yet" on its own. These cases pin that down without a
socket: they feed chunks the way `_read_responses` does, carrying the leftover
from one chunk into the next.
"""

from typing import Any, NamedTuple

import pytest

from lightsc import client


def _response(id: str, result: Any = True) -> str:
    return '{{"id": "{}", "jsonrpc": "2.0", "result": {}}}'.format(
        id, "true" if result is True else result
    )


# A bulb label holding the delimiters that used to be searched for. The old
# parser looked for "}{", "}[", "]{" and "][" in the raw buffer and would cut
# a response in half on a label like this one:
_TRAPPED_LABEL = '{"id": "a", "jsonrpc": "2.0", "result": ["}{ ][ }[ ]{"]}'

_NESTED = (
    '{"id": "b", "jsonrpc": "2.0", "result": '
    '[{"label": "fugu", "_lifx": {"mcu": {"firmware_version": "2.5"}}}]}'
)


class FramingCase(NamedTuple):
    chunks: tuple[str, ...]
    expected_ids: tuple[str, ...]
    expected_rest: str


_CASES: dict[str, FramingCase] = {
    "single": FramingCase(
        chunks=(_response(id="one"),),
        expected_ids=("one",),
        expected_rest="",
    ),
    "concatenated-no-delimiter": FramingCase(
        chunks=(_response(id="one") + _response(id="two"),),
        expected_ids=("one", "two"),
        expected_rest="",
    ),
    "split-mid-object": FramingCase(
        chunks=(_response(id="one")[:12], _response(id="one")[12:]),
        expected_ids=("one",),
        expected_rest="",
    ),
    "split-every-byte": FramingCase(
        chunks=tuple(_response(id="one") + _response(id="two")),
        expected_ids=("one", "two"),
        expected_rest="",
    ),
    "delimiters-inside-a-string": FramingCase(
        chunks=(_TRAPPED_LABEL,),
        expected_ids=("a",),
        expected_rest="",
    ),
    "nested-objects": FramingCase(
        chunks=(_NESTED,),
        expected_ids=("b",),
        expected_rest="",
    ),
    "batch-array": FramingCase(
        chunks=("[{}, {}]".format(_response(id="one"), _response(id="two")),),
        expected_ids=("one", "two"),
        expected_rest="",
    ),
    "array-then-object": FramingCase(
        chunks=("[{}]{}".format(_response(id="one"), _response(id="two")),),
        expected_ids=("one", "two"),
        expected_rest="",
    ),
    "whitespace-between": FramingCase(
        chunks=(
            "\n {} \r\n {}\n".format(_response(id="one"), _response(id="two")),
        ),
        expected_ids=("one", "two"),
        expected_rest="",
    ),
    "trailing-partial-is-kept": FramingCase(
        chunks=(_response(id="one") + '{"id": "two", "jsonr',),
        expected_ids=("one",),
        expected_rest='{"id": "two", "jsonr',
    ),
    "nothing-complete-yet": FramingCase(
        chunks=('{"id": "one"',),
        expected_ids=(),
        expected_rest='{"id": "one"',
    ),
}


class _RecordingClient(client.AsyncJSONRPCLightsClient):
    """A client that records what the parser hands to the dispatcher.

    Overriding `_handle_jsonrpc_response` keeps the test on the framing and
    off the pending-call bookkeeping, which has no entries here.
    """

    def __init__(self) -> None:
        super().__init__(url="tcp+jsonrpc://127.0.0.1:62010")
        self.dispatched: list[Any] = []

    def _handle_jsonrpc_response(self, response: Any) -> None:
        self.dispatched.append(response)

    def feed(self, chunks: tuple[str, ...]) -> str:
        buf = ""
        for chunk in chunks:
            buf += chunk
            buf = self._dispatch_responses(buf=buf)
        return buf


@pytest.mark.parametrize(
    "chunks, expected_ids, expected_rest",
    tuple(_CASES.values()),
    ids=tuple(_CASES),
)
def test_dispatch_responses(
    chunks: tuple[str, ...],
    expected_ids: tuple[str, ...],
    expected_rest: str,
) -> None:
    lightsd = _RecordingClient()

    rest = lightsd.feed(chunks=chunks)

    dispatched_ids = tuple(r["id"] for r in lightsd.dispatched)
    assert dispatched_ids == expected_ids
    assert rest == expected_rest


def test_delimiters_inside_a_string_survive() -> None:
    """The label is handed over whole, not cut at the first "}{"."""

    lightsd = _RecordingClient()

    lightsd.feed(chunks=(_TRAPPED_LABEL,))

    assert lightsd.dispatched[0]["result"] == ["}{ ][ }[ ]{"]
