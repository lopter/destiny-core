# SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import Any, TypeVar


class Request:
    def __init__(self, *args: Any) -> None:
        # The JSON-RPC methods lightsd exposes take positional parameters, so
        # the order in which a subclass forwards its arguments here is the
        # order lightsd expects them in:
        self.params = args


# Exported so that callers can write generic signatures over requests; lightsc
# itself keys its method table on `type[Request]`:
RequestClass = TypeVar("RequestClass", bound=Request)


class SetLightFromHSBK(Request):
    def __init__(
        self,
        targets: list[str],
        h: float,
        s: float,
        b: float,
        k: int,
        transition_ms: int,
    ) -> None:
        super().__init__(targets, h, s, b, k, transition_ms)


class GetLightState(Request):
    def __init__(self, targets: list[str]) -> None:
        super().__init__(targets)


class PowerOff(Request):
    def __init__(self, targets: list[str]) -> None:
        super().__init__(targets)


class PowerOn(Request):
    def __init__(self, targets: list[str]) -> None:
        super().__init__(targets)


class PowerToggle(Request):
    def __init__(self, targets: list[str]) -> None:
        super().__init__(targets)


class SetWaveform(Request):
    def __init__(
        self,
        targets: list[str],
        waveform: str,
        h: float,
        s: float,
        b: float,
        k: int,
        period_ms: int,
        cycles: int,
        skew_ratio: float,
        transient: bool = True,
    ) -> None:
        super().__init__(
            targets,
            waveform,
            h,
            s,
            b,
            k,
            period_ms,
            cycles,
            skew_ratio,
            transient,
        )
