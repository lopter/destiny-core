# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click

from pathlib import Path

from typing import Any, IO
from . import utils


@click.group(
    help=f"Execute cryptsetup related actions",
)
def cryptsetup() -> None:
    pass


# Unfortunately it looks like you can use the PiKVM API to
# execute a macro script. See: https://docs.pikvm.org/api/
@cryptsetup.command(
    name="genkey2thumbdrive",
    help="Setup a key for use with LUKS on a fresh USB stick",
)
@click.option(
    "-d", "--drive",
    help="The device/drive to write the key on",
    type=click.File(mode="wb"),
)
@click.option(
    "-o", "--offset",
    help="The offset to write key on the device",
    type=click.IntRange(min=0),
)
@utils.pass_store.pass_name_option(
    help="Name of the (binary) file pass with the key",
)
def genkey2thumbdrive(drive: IO[Any], offset: int, pass_name: str) -> None:
    key_size = 4096
    with Path("/dev/urandom").open(mode="rb") as fp:
        key = fp.read(key_size)
        got = len(key)
        assert got == key_size, f"Expected 4KiB from /dev/urandom got: {got}B"
    utils.pass_store.set(pass_name, key)
    if offset:
        assert drive.seek(offset) == offset, f"Couldn't seek to offset {offset}"
    assert drive.write(key) == key_size, "Couldn't write the key to the drive"
    drive.close()
