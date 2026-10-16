# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

from lightsc import create_async_lightsd_connection, requests


async def set_light(
    lightsd_url: str,
    lightsd_target: str,
    emissions_gco2eq_per_kwh: int,
) -> None:
    # TODO:
    #
    # compute hsbk as continuous values for a (blue-orange or
    # red/brownish-green?) gradient based on emissions_gco2eq_per_kwh. I was
    # thinking we could also set the brightness according to the load, but it
    # might be more useful to help with the color.
    thresholds: tuple[tuple[int, float], ...] = (
        (500, 0.0),
        (300, 35.0),
        (200, 60.0),
        (150, 70.0),
        (100, 90.0),
    )
    for upper_bound, h in thresholds:
        if emissions_gco2eq_per_kwh >= upper_bound:
            break
    else:  # python will enter this branch if we don't break out of the for loop
        h = 130.0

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
                s=1,
                b=0.8,
                k=4000,
                transition_ms=1000,
            )
        )
