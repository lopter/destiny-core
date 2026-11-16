# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import itertools

from lightsc import create_async_lightsd_connection, requests

# (gCO2eq/kWh, hue) points sorted by gCO2eq/kWh, the hue is linear
# between two points. Values outside of the first and last points are
# clamped to them. It goes from green to yellow, orange and red, then
# below 0 to wrap through magenta to purple (-90 is 270).
HUE_STOPS: tuple[tuple[int, float], ...] = (
    (30, 120),
    (150, 60),
    (300, 25),
    (500, 0),
    (1000, -90),
)

SATURATION = 1.0
BRIGHTNESS = 0.1
DIMMED_BRIGHTNESS = 0.0625
KELVIN = 4000
TRANSITION_MS = 10000


async def set_light(
    lightsd_url: str,
    lightsd_target: str,
    emissions_gco2eq_per_kwh: int,
) -> None:
    h = hue(emissions_gco2eq_per_kwh)
    b = brightness(h)

    async with (
        create_async_lightsd_connection(lightsd_url) as client,
        client.batch() as batch,
    ):
        targets = [lightsd_target]
        batch.append(requests.PowerOn(targets))
        batch.append(
            requests.SetLightFromHSBK(
                targets,
                h,
                SATURATION,
                b,
                k=KELVIN,
                transition_ms=TRANSITION_MS,
            )
        )


def hue(emissions_gco2eq_per_kwh: int) -> float:
    min_value, max_value = HUE_STOPS[0][0], HUE_STOPS[-1][0]
    value = min(max(emissions_gco2eq_per_kwh, min_value), max_value)
    for (x0, h0), (x1, h1) in itertools.pairwise(HUE_STOPS):
        if value <= x1:
            return (h0 + (h1 - h0) * (value - x0) / (x1 - x0)) % 360
    raise ValueError(
        f"No HUE_STOPS interval holds {value}gCO2eq/kWh, the points "
        f"must be sorted by gCO2eq/kWh: {HUE_STOPS}"
    )


def brightness(hue: float) -> float:
    if hue <= 60 or hue >= 270:
        # Yellow to red and purple look brighter than green on the bulb.
        return DIMMED_BRIGHTNESS
    return BRIGHTNESS
