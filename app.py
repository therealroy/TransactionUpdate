"""Courier transaction upload page. Run: python app.py"""
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv
from flask import Flask, render_template, request

import db
from report import COLUMNS, ReportError, read_report

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB

# A previewed file waits here until it is uploaded.
WAITING = Path(tempfile.gettempdir()) / "courier-import"
WAITING.mkdir(exist_ok=True)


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


@app.post("/preview")
def preview():
    upload = request.files.get("report")
    if not upload or not upload.filename:
        return page(400, error="Choose a report file first.")
    data = upload.read()
    try:
        report = read_report(data)
        connection = db.connect()
        try:
            existing = db.count_existing(connection, report.rows)
        finally:
            connection.close()
        target = f"{os.environ['DB_NAME']}.{db.table_name()}"
    except PROBLEMS as error:
        return page(400, error=explain(error))

    remove_old_files()
    token = uuid.uuid4().hex
    (WAITING / f"{token}.xls").write_bytes(data)
    return page(
        report=report,
        filename=upload.filename,
        token=token,
        existing=existing,
        new=len(report.rows) - existing,
        target=target,
    )


@app.post("/upload")
def upload():
    token = request.form.get("token", "")
    path = WAITING / f"{token}.xls"
    if not re.fullmatch(r"[0-9a-f]{32}", token) or not path.exists():
        return page(400, error="This preview has expired or was already uploaded. Choose the file again.")
    try:
        report = read_report(path.read_bytes())
        connection = db.connect()
        try:
            inserted, skipped = db.insert_rows(connection, report.rows)
        finally:
            connection.close()
    except PROBLEMS as error:
        return page(500, error=f"{explain(error)} No rows were saved.")
    path.unlink(missing_ok=True)
    return page(
        done=True,
        inserted=inserted,
        skipped=skipped,
        rejected=len(report.rejected),
        target=f"{os.environ['DB_NAME']}.{db.table_name()}",
    )


@app.errorhandler(413)
def too_large(_):
    return page(413, error="The file is larger than 100 MB.")


if __name__ == "__main__":
    # 127.0.0.1 means only this computer can open the page. It has no login,
    # so do not expose it to a network as it is.
    app.run(host="127.0.0.1", port=int(os.environ.get("APP_PORT", "8090")))
