# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared helpers for form commands."""

import datetime
import logging

from pathlib import Path

import click
import pymupdf


def validate_date(
    _ctx: click.Context,
    _param: click.Parameter,
    value: str,
) -> str:
    """Click callback that validates a YYYY-MM-DD date string."""
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise click.BadParameter(
            f"invalid date {value!r}, expected YYYY-MM-DD"
        )
    return value


def collate_receipts(
    doc: pymupdf.Document,
    receipts_path: Path,
) -> None:
    """Append receipt PDFs listed in receipts_path to doc."""
    with receipts_path.open() as fp:
        for lineno, line in enumerate(fp, start=1):
            path_str = line.strip()
            if not path_str:
                continue
            receipt_path = Path(path_str)
            if not receipt_path.is_file():
                raise click.ClickException(
                    f"{receipts_path}:{lineno}: "
                    f"receipt not found: {receipt_path}"
                )
            logging.info(f"Collating {receipt_path}")
            receipt_doc = pymupdf.open(receipt_path)
            doc.insert_pdf(receipt_doc)
            receipt_doc.close()
