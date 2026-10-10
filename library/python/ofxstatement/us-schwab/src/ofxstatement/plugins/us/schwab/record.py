# Copyright (C) 2017 Louis Opter <louis@opter.org>
# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import enum
import os

from typing import List


class CsvIndexes(enum.Enum):

    DATE = 0
    STATUS = 1
    TYPE = 2
    CHECK_NUMBER = 3
    DESCRIPTION = 4
    WITHDRAWAL = 5
    DEPOSIT = 6
    BALANCE = 7


class Record:

    date: str = ""
    status: str = ""
    type: str = ""
    check_number: str = ""
    description: str = ""
    withdrawal: str = ""
    deposit: str = ""
    balance: str = ""

    def __init__(self, line: List[str]) -> None:
        print("line: {}".format(line))
        for index in CsvIndexes:
            setattr(self, index.name.lower(), line[index.value].strip())

    def __repr__(self) -> str:
        linesep = "{}  ".format(os.linesep)
        return "<{}({}{}) object at 0x{:x}>".format(
            self.__class__.__name__,
            linesep,
            ",{}".format(linesep).join(
                "{}={}".format(attrname, getattr(self, attrname.lower()))
                for attrname in map(lambda idx: idx.name.lower(), CsvIndexes)
            ),
            id(self),
        )
