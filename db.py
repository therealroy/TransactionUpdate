"""MySQL connection, table creation and insert."""
import os
import re

import mysql.connector

from report import COLUMNS

BATCH = 1000
NAMES = [c.name for c in COLUMNS]
TEXT_NAMES = [c.name for c in COLUMNS if c.kind == "text"]


class TableError(Exception):
    """The target table cannot be used."""


def table_name():
    name = os.environ.get("DB_TABLE", "courier_transactions")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
        raise TableError("DB_TABLE may only contain letters, digits and underscores.")
    return name


def connect():
    return mysql.connector.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ["DB_USER"],
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ["DB_NAME"],
        charset="utf8mb4",
        connection_timeout=10,
    )


def _create_sql(table):
    return f"""
    CREATE TABLE `{table}` (
        id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        awb_no         VARCHAR(30)   NOT NULL,
        booking_date   DATE          NOT NULL,
        customer       VARCHAR(150)  NULL,
        consignee_name VARCHAR(150)  NULL,
        consignee_pin  VARCHAR(15)   NULL,
        origin         VARCHAR(60)   NULL,
        destination    VARCHAR(60)   NULL,
        product        VARCHAR(10)   NULL,
        vendor         VARCHAR(20)   NULL,
        forwarding_no  VARCHAR(60)   NULL,
        pcs            INT           NULL,
        weight         DECIMAL(12,3) NULL,
        vol_weight     DECIMAL(12,3) NULL,
        cod_amount     DECIMAL(12,2) NULL,
        delivery_date  DATE          NULL,
        delivery_time  TIME          NULL,
        receiver_name  VARCHAR(100)  NULL,
        user_id        VARCHAR(50)   NULL,
        last_scan      VARCHAR(255)  NULL,
        created_at     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_awb_no (awb_no),
        KEY ix_booking_date (booking_date),
        KEY ix_customer (customer)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """


def _table_exists(cursor, table):
    """True if the table is there and usable, False if it is not there."""
    cursor.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = %s",
        (table,),
    )
    found = {row[0].lower() for row in cursor.fetchall()}
    if not found:
        return False
    missing = [name for name in NAMES if name not in found]
    if missing:
        raise TableError(
            f"A different table called '{table}' already exists in this database "
            f"(it has no {', '.join(missing)}). Set another DB_TABLE name in .env."
        )
    # Skipping existing AWBs depends on a unique key on awb_no alone.
    cursor.execute(
        "SELECT index_name FROM information_schema.statistics "
        "WHERE table_schema = DATABASE() AND table_name = %s AND non_unique = 0 "
        "GROUP BY index_name HAVING COUNT(*) = 1 AND LOWER(MAX(column_name)) = 'awb_no'",
        (table,),
    )
    if not cursor.fetchall():
        raise TableError(f"Table '{table}' has no unique key on awb_no.")
    return True


def existing_awbs(connection, awbs):
    """Which of these AWB numbers are already in the table, in upper case."""
    table = table_name()
    cursor = connection.cursor()
    if not _table_exists(cursor, table):
        return set()
    found = set()
    for start in range(0, len(awbs), BATCH):
        batch = awbs[start:start + BATCH]
        marks = ",".join(["%s"] * len(batch))
        cursor.execute(f"SELECT awb_no FROM `{table}` WHERE awb_no IN ({marks})", batch)
        found.update(row[0].upper() for row in cursor.fetchall())
    return found


def insert_rows(connection, files):
    """Insert new AWBs and skip existing ones. Returns (inserted, skipped).

    files gives one list of rows per report. Everything is one transaction: if
    any row of any file fails, nothing is saved.
    """
    table = table_name()
    cursor = connection.cursor()
    if not _table_exists(cursor, table):
        cursor.execute(_create_sql(table))

    columns = ", ".join(NAMES)
    one_row = "(" + ", ".join(["%s"] * len(NAMES)) + ")"
    inserted = total = 0
    try:
        for rows in files:
            total += len(rows)
            for start in range(0, len(rows), BATCH):
                batch = rows[start:start + BATCH]
                # awb_no = awb_no leaves an existing row untouched. INSERT IGNORE
                # is not used because it would also hide real data errors.
                cursor.execute(
                    f"INSERT INTO `{table}` ({columns}) VALUES "
                    + ", ".join([one_row] * len(batch))
                    + f" ON DUPLICATE KEY UPDATE awb_no = `{table}`.awb_no",
                    [row[name] for row in batch for name in NAMES],
                )
                inserted += cursor.rowcount
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return inserted, total - inserted


def search(connection, text="", column="", start=None, end=None, page=1, size=50):
    """Find saved shipments, newest first. Returns (rows, total, page).

    text is looked for anywhere in one text column, or in all of them.
    """
    table = table_name()
    cursor = connection.cursor(dictionary=True)
    plain = connection.cursor()
    if not _table_exists(plain, table):
        return [], 0, 1

    where, values = ["1 = 1"], []
    if text:
        names = [column] if column in TEXT_NAMES else TEXT_NAMES
        pattern = "%" + re.sub(r"([!%_])", r"!\1", text) + "%"
        where.append("(" + " OR ".join(f"{name} LIKE %s ESCAPE '!'" for name in names) + ")")
        values += [pattern] * len(names)
    if start:
        where.append("booking_date >= %s")
        values.append(start)
    if end:
        where.append("booking_date <= %s")
        values.append(end)
    condition = " AND ".join(where)

    plain.execute(f"SELECT COUNT(*) FROM `{table}` WHERE {condition}", values)
    total = plain.fetchone()[0]
    page = min(max(page, 1), max(1, -(-total // size)))
    cursor.execute(
        f"SELECT {', '.join(NAMES)} FROM `{table}` WHERE {condition} "
        "ORDER BY booking_date DESC, id DESC LIMIT %s OFFSET %s",
        values + [size, (page - 1) * size],
    )
    return cursor.fetchall(), total, page
