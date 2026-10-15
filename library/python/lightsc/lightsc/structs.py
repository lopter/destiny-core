# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import dataclasses
from typing import Any, Self


class Struct:
    pass


@dataclasses.dataclass(frozen=True)
class LightBulb(Struct):
    label: str
    power: bool
    h: float
    s: float
    b: float
    k: int
    tags: list[str]

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> Self:
        h, s, b, k = state["hsbk"]
        return cls(
            label=state["label"],
            power=state["power"],
            h=h,
            s=s,
            b=b,
            k=k,
            tags=state["tags"],
        )
