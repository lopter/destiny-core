# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: AGPL-3.0-only

"""Blue Shield of California super bill generation.

Generates a super bill PDF with an optional itemized report
from a CSV file, and collates receipt PDFs.
"""

import csv
import decimal

from pathlib import Path

import click
import pymupdf
import weasyprint

from . import common


SUPERBILL_CSS = """\
table {
    width: 100%;
    border-collapse: collapse;
    font-family: Helvetica, sans-serif;
    font-size: 12pt;
    border: 0.5pt solid #bfbfbf;
}
td {
    border: 0.5pt solid #bfbfbf;
    padding: 5pt 8pt;
}
td.label {
    font-weight: bold;
    width: 35%;
    background-color: #f2f2f2;
}
"""

REPORT_CSS = """\
table {
    width: 100%;
    border-collapse: collapse;
    font-family: Helvetica, sans-serif;
    font-size: 11pt;
    border: 0.5pt solid #bfbfbf;
}
th, td {
    border: 0.5pt solid #bfbfbf;
    padding: 5pt 8pt;
    text-align: left;
}
th {
    background-color: #d9e2f3;
    font-weight: bold;
}
td.amount {
    text-align: right;
}
tr.total td {
    font-weight: bold;
    border-top: 1pt solid #000;
}
"""

REQUIRED_REPORT_COLUMNS = {"service_date", "procedure_code", "amount"}
OPTIONAL_REPORT_COLUMN = "diagnosis_code"


# -- Validation callbacks ---------------------------------------------------

def _validate_decimal(
    _ctx: click.Context,
    _param: click.Parameter,
    value: str,
) -> decimal.Decimal:
    try:
        d = decimal.Decimal(value)
    except decimal.InvalidOperation:
        raise click.BadParameter(
            f"invalid decimal value {value!r}"
        )
    if d <= 0:
        raise click.BadParameter(
            f"amount must be positive, got {value!r}"
        )
    return d


# -- HTML generation --------------------------------------------------------

def _build_superbill_html(
    patient: str,
    birthdate: str,
    service_start: str,
    service_end: str,
    provider_name: str,
    provider_npi: str | None,
    provider_address: str | None,
    amount_billed: decimal.Decimal,
) -> str:
    rows: list[tuple[str, str]] = [
        ("Patient", patient),
        ("Birthdate", birthdate),
        ("Service Start", service_start),
        ("Service End", service_end),
        ("Provider Name", provider_name),
    ]
    if provider_npi is not None:
        rows.append(("Provider NPI", provider_npi))
    if provider_address is not None:
        rows.append(("Provider Address", provider_address))
    rows.append(("Amount Billed", f"${amount_billed:,.2f}"))

    table_rows = "\n".join(
        f"<tr>"
        f"<td class=\"label\">{label}</td>"
        f"<td>{value}</td>"
        f"</tr>"
        for label, value in rows
    )
    return f"<table>{table_rows}</table>"


def _parse_report(
    report_path: Path,
    amount_billed: decimal.Decimal,
) -> tuple[list[dict[str, str]], bool]:
    """Parse and validate the report CSV.

    Returns a tuple of (rows, has_diagnosis_code).
    """
    with report_path.open(newline="") as fp:
        reader = csv.DictReader(fp)
        fieldnames = set(reader.fieldnames or [])

        missing = REQUIRED_REPORT_COLUMNS - fieldnames
        if missing:
            raise click.ClickException(
                f"{report_path}: missing required columns: "
                f"{', '.join(sorted(missing))}"
            )

        has_diagnosis = OPTIONAL_REPORT_COLUMN in fieldnames
        rows = list(reader)

    total = decimal.Decimal(0)
    for i, row in enumerate(rows, start=2):
        try:
            total += decimal.Decimal(row["amount"])
        except decimal.InvalidOperation:
            raise click.ClickException(
                f"{report_path}:{i}: invalid amount "
                f"{row['amount']!r}"
            )

    if total != amount_billed:
        raise click.ClickException(
            f"report total ${total:,.2f} does not match "
            f"--amount-billed ${amount_billed:,.2f}"
        )

    return rows, has_diagnosis


def _build_report_html(
    rows: list[dict[str, str]],
    has_diagnosis: bool,
) -> str:
    headers = ["Service Date", "Procedure Code"]
    keys = ["service_date", "procedure_code"]
    if has_diagnosis:
        headers.append("Diagnosis Code")
        keys.append(OPTIONAL_REPORT_COLUMN)
    headers.append("Amount")
    keys.append("amount")

    header_cells = "".join(f"<th>{h}</th>" for h in headers)
    thead = f"<tr>{header_cells}</tr>"

    body_rows: list[str] = []
    total = decimal.Decimal(0)
    for row in rows:
        cells: list[str] = []
        for key in keys:
            value = row.get(key, "")
            if key == "amount":
                amount = decimal.Decimal(value)
                total += amount
                cells.append(
                    f"<td class=\"amount\">"
                    f"${amount:,.2f}</td>"
                )
            else:
                cells.append(f"<td>{value}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    colspan = len(headers) - 1
    total_row = (
        f"<tr class=\"total\">"
        f"<td colspan=\"{colspan}\">Total</td>"
        f"<td class=\"amount\">${total:,.2f}</td>"
        f"</tr>"
    )
    body_rows.append(total_row)

    tbody = "\n".join(body_rows)
    return f"<table>{thead}\n{tbody}</table>"


# -- PDF generation ---------------------------------------------------------

PAGE_CSS = """\
@page {
    size: letter portrait;
    margin: 36pt;
}
"""


def _render_html_to_pdf(
    html: str,
    table_css: str,
) -> bytes:
    """Render an HTML table to a landscape PDF via weasyprint."""
    css = weasyprint.CSS(string=PAGE_CSS + table_css)
    doc = weasyprint.HTML(string=html)
    return doc.write_pdf(stylesheets=[css])


# -- Click command ----------------------------------------------------------

@click.command(
    name="blueshield-ca",
    help=(
        "Generate a Blue Shield of California super bill "
        "PDF with optional itemized report."
    ),
)
@click.option(
    "-o", "--output",
    "output_path",
    help="Path for the output PDF",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
)
@click.option(
    "--patient",
    required=True,
    default="Louis Opter",
    show_default=True,
)
@click.option(
    "--birthdate",
    required=True,
    callback=common.validate_date,
    help="Patient birthdate as YYYY-MM-DD",
)
@click.option(
    "--service-start",
    required=True,
    callback=common.validate_date,
    help="Service start date as YYYY-MM-DD",
)
@click.option(
    "--service-end",
    required=True,
    callback=common.validate_date,
    help="Service end date as YYYY-MM-DD",
)
@click.option(
    "--provider-name",
    required=True,
)
@click.option(
    "--provider-npi",
    default=None,
    help="Provider NPI number",
)
@click.option(
    "--provider-address",
    default=None,
    help="Provider address",
)
@click.option(
    "--amount-billed",
    required=True,
    callback=_validate_decimal,
    help="Total amount billed (positive decimal)",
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
    "--report",
    "report_path",
    help=(
        "Path to a CSV with columns: service_date, "
        "procedure_code, amount "
        "(optional: diagnosis_code)"
    ),
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path,
    ),
    default=None,
)
def blueshield_ca(
    output_path: Path,
    patient: str,
    birthdate: str,
    service_start: str,
    service_end: str,
    provider_name: str,
    provider_npi: str | None,
    provider_address: str | None,
    amount_billed: decimal.Decimal,
    receipts: Path,
    report_path: Path | None,
) -> None:
    superbill_html = _build_superbill_html(
        patient=patient,
        birthdate=birthdate,
        service_start=service_start,
        service_end=service_end,
        provider_name=provider_name,
        provider_npi=provider_npi,
        provider_address=provider_address,
        amount_billed=amount_billed,
    )
    superbill_pdf = _render_html_to_pdf(
        html=superbill_html,
        table_css=SUPERBILL_CSS,
    )

    doc = pymupdf.open(
        stream=superbill_pdf, filetype="pdf",
    )

    if report_path is not None:
        rows, has_diagnosis = _parse_report(
            report_path=report_path,
            amount_billed=amount_billed,
        )
        report_html = _build_report_html(
            rows=rows,
            has_diagnosis=has_diagnosis,
        )
        report_pdf = _render_html_to_pdf(
            html=report_html,
            table_css=REPORT_CSS,
        )
        report_doc = pymupdf.open(
            stream=report_pdf, filetype="pdf",
        )
        doc.insert_pdf(report_doc)
        report_doc.close()

    common.collate_receipts(
        doc=doc, receipts_path=receipts,
    )
    doc.save(output_path)
    doc.close()

    click.echo(f"Wrote {output_path}", err=True)
