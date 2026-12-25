"""Courier transaction upload page. Run: python app.py"""
import os
import re
import tempfile
import time
import uuid
from datetime import date, datetime, time as clock, timedelta
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv
from flask import Flask, render_template, request

import db
from report import COLUMNS, ReportError, read_report

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB for all files together

PAGE_SIZE = 50

# Previewed files wait here until they are uploaded.
WAITING = Path(tempfile.gettempdir()) / "courier-import"
WAITING.mkdir(exist_ok=True)


@app.template_filter("show")
def show(value):
    """Format one database value for a table cell."""
    if value is None:
        return ""
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, timedelta):  # how MySQL returns a TIME
        value = (datetime.min + value).time()
    if isinstance(value, clock):
        return value.strftime("%H:%M")
    return value


def page(status=200, **values):
    return render_template("page.html", columns=COLUMNS, **values), status


def explain(error):
    """Turn a known problem into a message for the page."""
    if isinstance(error, KeyError):
        return f"{error.args[0]} is missing. Copy .env.example to .env and fill it in."
    if isinstance(error, mysql.connector.Error):
        return f"MySQL error: {error.msg}"
    return str(error)


PROBLEMS = (ReportError, db.TableError, mysql.connector.Error, KeyError)


def remove_old_files():
    for path in WAITING.glob("*.xls"):
        if time.time() - path.stat().st_mtime > 24 * 3600:
            path.unlink(missing_ok=True)


@app.get("/")
def home():
    return page()


def period_end(report):
    """Last day of the report period, used to put the newest report first."""
    try:
        return datetime.strptime(report.period.split(" to ")[1], "%d/%m/%Y")
    except (IndexError, ValueError):
        return datetime.min


@app.post("/preview")
def preview():
    uploads = [f for f in request.files.getlist("report") if f.filename]
    if not uploads:
        return page(400, error="Choose at least one report file first.")

    files, unreadable = [], []
    for item in uploads:
        data = item.read()
        try:
            files.append((item.filename, data, read_report(data)))
        except ReportError as error:
            unreadable.append((item.filename, str(error)))
    if not files:
        return page(400, error="None of the files could be read.", unreadable=unreadable)
    # The first copy of an AWB is the one saved, so the newest report goes first.
    files.sort(key=lambda f: period_end(f[2]), reverse=True)

    try:
        connection = db.connect()
        try:
            seen = db.existing_awbs(
                connection, [row["awb_no"] for _, _, report in files for row in report.rows]
            )
        finally:
            connection.close()
        target = f"{os.environ['DB_NAME']}.{db.table_name()}"
    except PROBLEMS as error:
        return page(400, error=explain(error))

    summary = []
    for name, _, report in files:
        awbs = {row["awb_no"].upper() for row in report.rows}
        new = len(awbs - seen)
        seen |= awbs
        summary.append(
            dict(name=name, period=report.period, new=new,
                 skipped=len(awbs) - new, rejected=len(report.rejected))
        )

    remove_old_files()
    token = uuid.uuid4().hex
    for number, (_, data, _) in enumerate(files):
        (WAITING / f"{token}-{number:04}.xls").write_bytes(data)
    return page(
        files=summary,
        unreadable=unreadable,
        token=token,
        new=sum(f["new"] for f in summary),
        skipped=sum(f["skipped"] for f in summary),
        rejected=[(name, *row) for name, _, report in files for row in report.rejected],
        time_warnings=[(name, *row) for name, _, report in files for row in report.time_warnings],
        cleared_dates=sum(report.cleared_dates for _, _, report in files),
        first_rows=files[0][2].rows[:10],
        target=target,
    )


@app.post("/upload")
def upload():
    token = request.form.get("token", "")
    paths = sorted(WAITING.glob(f"{token}-*.xls")) if re.fullmatch(r"[0-9a-f]{32}", token) else []
    if not paths:
        return page(400, error="This preview has expired or was already uploaded. Choose the files again.")
    rejected = 0

    def each_file():
        nonlocal rejected
        for path in paths:
            report = read_report(path.read_bytes())
            rejected += len(report.rejected)
            yield report.rows

    try:
        connection = db.connect()
        try:
            inserted, skipped = db.insert_rows(connection, each_file())
        finally:
            connection.close()
    except PROBLEMS as error:
        return page(500, error=f"{explain(error)} No rows were saved.")
    for path in paths:
        path.unlink(missing_ok=True)
    return page(
        done=True,
        file_count=len(paths),
        inserted=inserted,
        skipped=skipped,
        rejected=rejected,
        target=f"{os.environ['DB_NAME']}.{db.table_name()}",
    )


@app.get("/shipments")
def shipments():
    query = {name: request.args.get(name, "").strip() for name in ("q", "column", "start", "end")}
    values = dict(query=query, columns=COLUMNS, rows=[], total=0, number=1, pages=1, size=PAGE_SIZE)
    try:
        start, end = (
            date.fromisoformat(query[name]) if query[name] else None for name in ("start", "end")
        )
    except ValueError:
        return render_template("shipments.html", error="Enter a valid date.", **values), 400
    try:
        connection = db.connect()
        try:
            rows, total, number = db.search(
                connection, query["q"], query["column"], start, end,
                request.args.get("page", 1, type=int), PAGE_SIZE,
            )
        finally:
            connection.close()
    except PROBLEMS as error:
        return render_template("shipments.html", error=explain(error), **values), 500
    values.update(rows=rows, total=total, number=number, pages=max(1, -(-total // PAGE_SIZE)))
    return render_template("shipments.html", **values)


@app.errorhandler(413)
def too_large(_):
    return page(413, error="The files are larger than 1 GB in total. Upload fewer files at a time.")


if __name__ == "__main__":
    # 127.0.0.1 means only this computer can open the page. It has no login,
    # so do not expose it to a network as it is.
    app.run(host="127.0.0.1", port=int(os.environ.get("APP_PORT", "8090")))
