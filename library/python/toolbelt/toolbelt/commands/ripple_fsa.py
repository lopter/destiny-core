"""Rippling FSA claim form operations.

Fill and collate FSA & Commuter Claim Form PDFs in two passes:
``bundle`` fills fields and appends receipts (no SSN or date),
``date-and-ssn`` adds the SSN and date just before submission.
"""

import datetime
import logging

from pathlib import Path
from typing import Optional

import click
import pymupdf  # type: ignore[import-untyped]


# Field coordinates measured from the source PDF.
# Each entry: (page, x, y_baseline, max_width)
#   - x: where the underscore blank begins
#   - y_baseline: text insertion baseline
#   - max_width: available width before overshooting the blank
FIELD_MAP: dict[str, tuple[int, float, float, float]] = {
    # --- Page 0 - Section 1: Employee Information ---
    "employee_name":    (0, 155.0, 228.9, 155.0),
    "employee_ssn":     (0, 399.0, 228.9, 133.0),
    "employer_name":    (0, 152.0, 255.3, 376.0),
    # --- Page 0 - Section 2: Reimbursement Request ---
    "person":           (0, 301.0, 337.0, 222.0),
    "relationship":     (0, 295.0, 376.7, 222.0),
    "provider":         (0, 275.0, 403.1, 245.0),
    "date_range":       (0, 108.0, 442.8, 422.0),
    "description":      (0, 220.0, 469.2, 311.0),
    "description_2":    (0, 108.0, 482.5, 422.0),
    "description_3":    (0, 108.0, 495.7, 422.0),
    "expense_type":     (0, 108.0, 548.6, 422.0),
    "expensed_amount":  (0, 195.0, 575.0, 333.0),
    "amount_requested": (0, 280.0, 601.5, 245.0),
    "merchant_sig":     (0, 108.0, 667.6, 422.0),
    "remark":           (0, 230.0, 694.1, 309.0),
    "remark_2":         (0, 108.0, 707.3, 422.0),
    # --- Page 1 - Section 3: Claim Certification ---
    "signature":        (1, 170.0, 314.2, 176.0),
    "date":             (1, 384.0, 314.2, 154.0),
}

FONT_NAME = "helv"
FONT_SIZE = 10.0

EXPENSE_TYPE_MAP: dict[str, str] = {
    "general":   "General Purpose FSA",
    "limited":   "Limited Purpose FSA",
    "dependent": "Dependent Care FSA",
    "parking":   "Commuter - Parking expense",
    "transit":   "Commuter - Transit Expense",
}

_DEFAULT_INPUT = Path(
    "/stash/home/kal/syncthing/archives/medical/insurance"
    "/2025/claims/rippling_fsa_claims_presigned.pdf"
)


# -- Validation callbacks ---------------------------------------------------

def _validate_date_range(
    _ctx: click.Context,
    _param: click.Parameter,
    value: str,
) -> str:
    parts = value.split(":")
    if len(parts) not in (1, 2):
        raise click.BadParameter(
            f"expected YYYY-MM-DD[:YYYY-MM-DD], got {value!r}"
        )
    try:
        start = datetime.date.fromisoformat(parts[0])
    except ValueError:
        raise click.BadParameter(
            f"invalid start date {parts[0]!r}, "
            f"expected YYYY-MM-DD"
        )
    if len(parts) == 2:
        try:
            end = datetime.date.fromisoformat(parts[1])
        except ValueError:
            raise click.BadParameter(
                f"invalid end date {parts[1]!r}, "
                f"expected YYYY-MM-DD"
            )
        if end <= start:
            raise click.BadParameter(
                f"end date {end} must be later than "
                f"start date {start}"
            )
    return value


def _validate_date(
    _ctx: click.Context,
    _param: click.Parameter,
    value: str,
) -> str:
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise click.BadParameter(
            f"invalid date {value!r}, expected YYYY-MM-DD"
        )
    return value


# -- PDF helpers -------------------------------------------------------------

def _split_overflow(
    field_name: str,
    value: str,
) -> list[tuple[str, str]]:
    """Split value across continuation lines for multi-line fields.

    Returns a list of (suffix, text) pairs.  The first entry always
    has suffix="" (the primary field), subsequent entries have
    suffix="_2", "_3", etc.
    """
    suffixes = ["", "_2", "_3"]

    if field_name not in ("description", "remark"):
        return [("", value)]

    font = pymupdf.Font(fontname=FONT_NAME)
    result: list[tuple[str, str]] = []

    remaining = value
    for suffix in suffixes:
        key = f"{field_name}{suffix}" if suffix else field_name
        if key not in FIELD_MAP:
            break
        _, _, _, max_width = FIELD_MAP[key]
        text_width = font.text_length(
            text=remaining, fontsize=FONT_SIZE,
        )
        if text_width <= max_width:
            result.append((suffix, remaining))
            remaining = ""
            break

        split_at = len(remaining)
        while split_at > 0:
            candidate = remaining[:split_at]
            w = font.text_length(
                text=candidate, fontsize=FONT_SIZE,
            )
            if w <= max_width:
                break
            split_at -= 1

        space_pos = remaining.rfind(" ", 0, split_at)
        if space_pos > 0:
            split_at = space_pos + 1

        result.append((suffix, remaining[:split_at].rstrip()))
        remaining = remaining[split_at:].lstrip()

    if remaining:
        last_suffix, last_text = result[-1]
        result[-1] = (last_suffix, last_text + " " + remaining)

    return result


def _insert_field(
    doc: pymupdf.Document,
    field_key: str,
    value: str,
) -> None:
    """Insert a single text value at the coordinates for field_key."""

    page_num, x, y_baseline, max_width = FIELD_MAP[field_key]
    page = doc[page_num]

    font = pymupdf.Font(fontname=FONT_NAME)
    text_width = font.text_length(text=value, fontsize=FONT_SIZE)
    if text_width > max_width:
        ellipsis_width = font.text_length(
            text="...", fontsize=FONT_SIZE,
        )
        available = max_width - ellipsis_width
        while text_width > available and len(value) > 1:
            value = value[:-1]
            text_width = font.text_length(
                text=value, fontsize=FONT_SIZE,
            )
        value = value + "..."

    page.insert_text(
        point=pymupdf.Point(x, y_baseline),
        text=value,
        fontname=FONT_NAME,
        fontsize=FONT_SIZE,
        color=(0, 0, 0),
    )


def _fill_fields(
    doc: pymupdf.Document,
    values: dict[str, str],
) -> None:
    """Fill all given fields into the PDF document."""

    for field_name, value in values.items():
        if not value:
            continue

        overflow_lines = _split_overflow(
            field_name=field_name,
            value=value,
        )
        for suffix, line_value in overflow_lines:
            key = (
                f"{field_name}{suffix}" if suffix else field_name
            )
            if key not in FIELD_MAP:
                click.echo(
                    f"WARNING: text overflow for "
                    f"{field_name!r}, truncating "
                    f"continuation line {key!r}: "
                    f"{line_value!r}",
                    err=True,
                )
                break
            _insert_field(
                doc=doc, field_key=key, value=line_value,
            )


def _collate_receipts(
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


# -- Click commands ----------------------------------------------------------

@click.group(
    name="ripple-fsa",
    help="Rippling FSA claim form operations",
)
def ripple_fsa() -> None:
    pass


@ripple_fsa.command(
    name="bundle",
    help=(
        "Fill the FSA claim form (without SSN or date) "
        "and collate receipt PDFs."
    ),
)
@click.option(
    "-i", "--input",
    "input_path",
    help="Path to the blank (or pre-signed) claim form PDF",
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path,
    ),
    default=_DEFAULT_INPUT,
    required=True,
    show_default=True,
)
@click.option(
    "-o", "--output",
    "output_path",
    help="Path for the filled output PDF",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
)
@click.option(
    "--receipts",
    help=(
        "Path to a file listing receipt PDFs "
        "(one path per line) to collate"
    ),
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path,
    ),
    required=True,
)
@click.option(
    "--employee-name",
    required=True,
    default="Louis Opter",
    show_default=True,
)
@click.option(
    "--employer-name",
    required=True,
    default="Andyl, Inc",
    show_default=True,
)
@click.option(
    "--person",
    required=True,
    default="Louis Opter",
    show_default=True,
)
@click.option("--relationship", default=None)
@click.option("--provider", required=True)
@click.option(
    "--date-range",
    required=True,
    callback=_validate_date_range,
    help="Service date(s) as YYYY-MM-DD[:YYYY-MM-DD]",
)
@click.option("--description", required=True)
@click.option(
    "--expense-type",
    required=True,
    type=click.Choice(
        list(EXPENSE_TYPE_MAP.keys()), case_sensitive=False,
    ),
    default="general",
    show_default=True,
)
@click.option(
    "--expensed-amount",
    type=click.IntRange(min=1),
    default=None,
)
@click.option(
    "--requested-amount",
    required=True,
    type=click.IntRange(min=1),
)
@click.option("--remarks", default=None)
def bundle(
    input_path: Path,
    output_path: Path,
    receipts: Path,
    employee_name: str,
    employer_name: str,
    person: str,
    relationship: Optional[str],
    provider: str,
    date_range: str,
    description: str,
    expense_type: str,
    expensed_amount: Optional[int],
    requested_amount: int,
    remarks: Optional[str],
) -> None:
    values: dict[str, str] = {
        "employee_name":    employee_name,
        "employer_name":    employer_name,
        "person":           person,
        "provider":         provider,
        "date_range":       date_range,
        "description":      description,
        "expense_type":     EXPENSE_TYPE_MAP[expense_type],
        "amount_requested": str(requested_amount),
    }
    if relationship is not None:
        values["relationship"] = relationship
    if expensed_amount is not None:
        values["expensed_amount"] = str(expensed_amount)
    if remarks is not None:
        values["remark"] = remarks

    doc = pymupdf.open(input_path)
    _fill_fields(doc=doc, values=values)
    _collate_receipts(doc=doc, receipts_path=receipts)
    doc.save(output_path)
    doc.close()

    click.echo(f"Wrote {output_path}", err=True)


@ripple_fsa.command(
    name="date-and-ssn",
    help="Set the SSN and date on a previously bundled claim.",
)
@click.option(
    "-i", "--input",
    "input_path",
    help="Path to the bundled claim PDF (output of bundle)",
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path,
    ),
    required=True,
)
@click.option(
    "-o", "--output",
    "output_path",
    help="Path for the final output PDF",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
)
@click.option(
    "--ssn-file",
    help="Path to a file containing the SSN",
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path,
    ),
    required=True,
)
@click.option(
    "--date",
    "date_str",
    help="Signature date as YYYY-MM-DD",
    default=datetime.date.today().isoformat(),
    show_default=True,
    required=True,
    callback=_validate_date,
)
def date_and_ssn(
    input_path: Path,
    output_path: Path,
    ssn_file: Path,
    date_str: str,
) -> None:
    ssn = ssn_file.read_text(encoding="utf-8").strip()
    if not ssn:
        raise click.ClickException(
            f"SSN file is empty: {ssn_file}"
        )

    doc = pymupdf.open(input_path)
    _fill_fields(
        doc=doc,
        values={"employee_ssn": ssn, "date": date_str},
    )
    doc.save(output_path)
    doc.close()

    click.echo(f"Wrote {output_path}", err=True)
