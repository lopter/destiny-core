# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Show the state of an external signal on a light bulb.

An andon is the signal light that shows the state of a factory line.
This service polls an API and sets a lightsd bulb to match what the API
reports.
"""

import asyncio
import logging

import click

from . import elec6ymaps, lightsd

logger = logging.getLogger("andon.cli")


@click.command(
    help="""
Poll an API and show its state on a light bulb driven by lightsd.

Each option can also be set from the environment variable shown next to
it.
""",
)
@click.option(
    "--lightsd-url",
    envvar="ANDON_LIGHTSD_URL",
    required=True,
    show_envvar=True,
    help=(
        "URL to the lightsd command socket, for example "
        "unix:///run/lightsd/socket or tcp://localhost:1234."
    ),
)
@click.option(
    "--lightsd-target",
    envvar="ANDON_LIGHTSD_TARGET",
    required=True,
    show_envvar=True,
    help=(
        "The bulb to drive, in the lightsd target syntax: a label, "
        "#a-tag, or * for every bulb."
    ),
)
@click.option(
    "--electricity-maps-api-token",
    envvar="ANDON_ELECTRICITY_MAPS_API_TOKEN",
    required=True,
    show_envvar=True,
    help="Authentication token for the Electricity Maps API.",
)
def main(
    lightsd_url: str,
    lightsd_target: str,
    electricity_maps_api_token: str,
) -> None:
    logging.basicConfig(
        level=logging.INFO,
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    try:
        emissions_gco2eq_per_kwh = elec6ymaps.get_latest_caiso_carbon_intensity(
            electricity_maps_api_token
        )
        coroutine = lightsd.set_light(
            lightsd_url,
            lightsd_target,
            emissions_gco2eq_per_kwh,
        )
        asyncio.run(coroutine)
    except Exception:
        logger.exception(f"Could not update {lightsd_target}")
