..
   SPDX-FileCopyrightText: 2016-2026 Louis Opter <louis@opter.org>

   SPDX-License-Identifier: GPL-3.0-only

A Python client to control your smart bulbs through lightsd
===========================================================

lightsd_ is a daemon (background service) to control your LIFX_ WiFi "smart"
bulbs. This package allows you to make RPC calls to lightsd to control your
light bulbs from Python. It is built on top of the ``asyncio`` module and
requires Python ≥ 3.11, here is a complete example:

.. code-block:: python

   import asyncio
   import click

   from lightsc import create_async_lightsd_connection
   from lightsc.requests import (
       GetLightState,
       PowerOff,
       PowerOn,
       SetLightFromHSBK,
    )


   async def example(url, targets):
       async with create_async_lightsd_connection(url) as client:
           click.echo("Connected to lightsd running at {}".format(client.url))

           lights_state = await client.apply(GetLightState(targets))
           click.echo("Discovered {} bulbs: {}".format(
               len(lights_state.bulbs), lights_state.bulbs
           ))

           transition_ms = 600
           red_hsbk = (0., 1., 1., 3500)
           click.echo("Turning all bulbs to red in {}ms...".format(transition_ms))
           async with client.batch() as batch:
               batch.append(PowerOn(targets))
               batch.append(SetLightFromHSBK(targets, *red_hsbk, transition_ms=transition_ms))

           await asyncio.sleep(transition_ms / 1000)
           click.echo("{}ms transition done".format(transition_ms))

           click.echo("Restoring original state")
           async with client.batch() as batch:
               for b in lights_state.bulbs:
                   PowerState = PowerOn if b.power else PowerOff
                   hsbk = (b.h, b.s, b.b, b.k)

                   batch.append(PowerState([b.label]))
                   batch.append(SetLightFromHSBK([b.label], *hsbk, transition_ms=transition_ms))


   @click.command()
   @click.option("--lightsd-url", help="supported schemes: tcp+jsonrpc://, unix+jsonrpc://")
   @click.argument("bulb_targets", nargs=-1, required=True)
   def main(lightsd_url, bulb_targets):
       """This example will turn the targeted bulbs to red before restoring their
       original state.

       Read the `protocol docs`_ to learn how to format targets.

       If an URL is not provided this script will attempt to connect to lightsd's
       UNIX socket.

       .. _protocol docs: protocol.html#targeting-bulbs
       """

       asyncio.run(example(lightsd_url, bulb_targets))

   if __name__ == "__main__":
       main()

Connections
-----------

``create_async_lightsd_connection`` is an async context manager: it connects
on entry and closes on exit, so the background reader task and the socket are
released even if the body raises.

To own the connection's lifetime yourself, which is what a daemon holding one
open for as long as it runs needs, use the class directly:

.. code-block:: python

   client = lightsc.LightsClient(url=url)
   await client.connect()
   ...
   await client.close()

Urls
----

``connect`` accepts four schemes: ``tcp+jsonrpc://`` and ``unix+jsonrpc://``,
which is what lightsd's protocol documentation uses, and the bare ``tcp://``
and ``unix://``, which is what lightsd's own ``--listen`` options take. A url
can therefore be copied from either place:

.. code-block:: python

   async with create_async_lightsd_connection("tcp://localhost:62010") as c:
       ...

   async with create_async_lightsd_connection(
       "unix+jsonrpc:///run/lightsd/socket"
   ) as c:
       ...

Calling ``create_async_lightsd_connection`` with no url runs ``lightsd
--rundir`` to locate the socket of a lightsd installed on the same host.

Tests
-----

The suite stands up a fake lightsd on a loopback socket, so it needs neither
the network nor a lightsd:

.. code-block:: sh

   nix develop .#lightsc --command bash -c 'cd "$PKG_ROOT" && pytest -q'

``tests/test_live.py`` holds a round trip against a real lightsd and a real
bulb: it turns the bulb red for about a second, then restores whatever state
it found it in, power included. It drives hardware someone is probably in the
room with, so it runs only when both variables below are set. There is no
default target on purpose, so that no run can reach every bulb in a home by
accident:

.. code-block:: sh

   LIGHTSC_TEST_URL=tcp://lightsd.example.com:62010 \
       LIGHTSC_TEST_TARGET=desk pytest -q tests/test_live.py

.. _lightsd: https://www.lightsd.io/
.. _LIFX: http://lifx.co/

.. vim: set tw=80 spelllang=en spell:
