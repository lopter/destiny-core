# Copyright (C) 2017 Louis Opter <louis@opter.org>
# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import logging
import pdb
import sys

from . import (  # noqa
    locale,
)


class spawn_debugger_on_exception:

    def __init__(self, errmsg: str) -> None:
        self._errmsg = errmsg

    def __enter__(self) -> None:
        pass

    def __exit__(self, exc_type, exc_value, exc_tb) -> bool:
        if exc_value is not None:
            logging.exception(self._errmsg)
            logging.info("Press {} to exit the debugger".format(
                "^Z" if sys.platform.startswith("win32") else "^D"
            ))
            pdb.post_mortem()
            sys.exit(1)
