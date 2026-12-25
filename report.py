"""Reads ReportExcel.xls and turns it into clean rows.

The report has an .xls name, but inside it is an HTML table, so Excel
libraries cannot open it. It is read with lxml instead.
"""
import re
from collections import namedtuple
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

import lxml.html

# report heading, database column, kind, maximum text length
Column = namedtuple("Column", "heading name kind size")

COLUMNS = [
    Column("AWB No.", "awb_no", "text", 30),
    Column("Date", "booking_date", "date", None),
    Column("Customer", "customer", "text", 150),
    Column("Consignee Name", "consignee_name", "text", 150),
    Column("Consignee Pin", "consignee_pin", "text", 15),
    Column("Origin", "origin", "text", 60),
    Column("Destination", "destination", "text", 60),
    Column("Product", "product", "text", 10),
    Column("Vendor", "vendor", "text", 20),
    Column("Forwarding", "forwarding_no", "text", 60),
    Column("Pcs", "pcs", "int", None),
    Column("Weight", "weight", "decimal", None),
    Column("Vol Weight", "vol_weight", "decimal", None),
    Column("COD Amount", "cod_amount", "decimal", None),
    Column("Delv.Date", "delivery_date", "date", None),
    Column("Delv.Time", "delivery_time", "time", None),
    Column("Receiver Name", "receiver_name", "text", 100),
    Column("USER ID", "user_id", "text", 50),
    Column("Last Scan", "last_scan", "text", 255),
]
HEADINGS = [c.heading for c in COLUMNS]
REQUIRED = {"awb_no", "booking_date"}


class ReportError(Exception):
    """The file is not a report this tool can read."""


class Report:
    def __init__(self):
        self.period = ""
        self.rows = []              # clean rows, ready for the database
        self.rejected = []          # (row number, awb, reason): not uploaded
        self.time_warnings = []     # (row number, awb, original value)
        self.cleared_dates = 0      # undelivered rows whose Delv.Date is left empty


def _decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _cell(td):
    return td.text_content().replace("\xa0", " ").strip()


def _convert(value, column):
    """Return the Python value for one cell. Raises ValueError if it is invalid."""
    if value == "":
        return None
    if column.kind == "date":
        return datetime.strptime(value, "%d/%m/%Y").date()
    if column.kind == "time":
        match = re.fullmatch(r"(\d{2}):?(\d{2})", value)
        if not match:
            raise ValueError
        return time(int(match[1]), int(match[2]))
    if column.kind == "int":
        return int(value.replace(",", ""))
    if column.kind == "decimal":
        try:
            number = Decimal(value.replace(",", ""))
        except InvalidOperation:
            raise ValueError from None
        if not number.is_finite():
            raise ValueError
        return number
    if len(value) > column.size:
        raise ValueError(f"longer than {column.size} characters")
    return value


def read_report(data):
    """Read the bytes of a report file and return a Report."""
    if data[:4] in (b"\xd0\xcf\x11\xe0", b"PK\x03\x04"):
        raise ReportError(
            "This is a real Excel workbook. Upload the original ReportExcel.xls "
            "as downloaded, without opening and re-saving it in Excel."
        )
    text = _decode(data)
    if "<table" not in text.lower():
        raise ReportError("No table was found in this file.")

    parser = lxml.html.HTMLParser(huge_tree=True)
    table_rows = [
        [_cell(td) for td in tr.findall("td")]
        for tr in lxml.html.fromstring(text, parser=parser).iter("tr")
    ]
    if HEADINGS not in table_rows:
        raise ReportError(
            "The column headings do not match the transaction report. Expected: "
            + ", ".join(HEADINGS)
        )
    start = table_rows.index(HEADINGS)

    report = Report()
    match = re.search(r"Report From Date\s*:\s*([\d/]+)\s*to\s*Date\s*([\d/]+)", text)
    if match:
        report.period = f"{match[1]} to {match[2]}"

    seen = set()
    for number, cells in enumerate(table_rows[start + 1:], start=1):
        if not any(cells):
            continue
        if len(cells) != len(COLUMNS):
            report.rejected.append(
                (number, cells[0], f"has {len(cells)} columns instead of {len(COLUMNS)}")
            )
            continue
        _add_row(report, seen, number, cells)

    if not report.rows and not report.rejected:
        raise ReportError("The report has headings but no transactions.")
    return report


def _add_row(report, seen, number, cells):
    awb = cells[0]
    row = {}
    for column, value in zip(COLUMNS, cells):
        try:
            row[column.name] = _convert(value, column)
        except ValueError as error:
            if column.kind == "time":
                # An impossible time such as 1460 should not block the shipment.
                row[column.name] = None
                report.time_warnings.append((number, awb, value))
                continue
            detail = str(error) if column.kind == "text" else f"'{value}' is not valid"
            report.rejected.append((number, awb, f"{column.heading}: {detail}"))
            return
        if row[column.name] is None and column.name in REQUIRED:
            report.rejected.append((number, awb, f"{column.heading} is empty"))
            return

    key = awb.upper()
    if key in seen:
        report.rejected.append((number, awb, "AWB No. is repeated in this file"))
        return
    seen.add(key)

    # The report prints a Delv.Date even before delivery. With no time, no
    # receiver and no "Delivered" scan, it is not a real delivery date.
    delivered = (row["last_scan"] or "").lower().startswith("delivered")
    if not delivered and not cells[15] and not row["receiver_name"] and row["delivery_date"]:
        row["delivery_date"] = None
        report.cleared_dates += 1

    report.rows.append(row)
