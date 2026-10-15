# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import dataclasses
from typing import Any, Self, TypeVar

from . import structs


class Response:
    pass


# Exported so that callers can write generic signatures over responses;
# lightsc itself has no use for it:
ResponseClass = TypeVar("ResponseClass", bound=Response)


# `from_result` takes the `result` member of a JSON-RPC response, which is
# whatever lightsd put on the wire, hence `Any`. Keeping these constructors
# here is what lets the client hold the method table without knowing how any
# of lightsd's results are shaped.


@dataclasses.dataclass(frozen=True)
class Bool(Response):
    value: bool

    @classmethod
    def from_result(cls, result: Any) -> Self:
        return cls(value=result)


@dataclasses.dataclass(frozen=True)
class LightsState(Response):
    bulbs: list[structs.LightBulb]

    @classmethod
    def from_result(cls, result: Any) -> Self:
        return cls(
            bulbs=[structs.LightBulb.from_state(state) for state in result]
        )
