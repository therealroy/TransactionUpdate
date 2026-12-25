"""MySQL connection, table creation and insert."""
import os
import re

import mysql.connector

from report import COLUMNS

BATCH = 1000
NAMES = [c.name for c in COLUMNS]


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


def count_existing(connection, rows):
    """How many of these AWB numbers are already in the table. Changes nothing."""
    table = table_name()
    cursor = connection.cursor()
    if not _table_exists(cursor, table):
        return 0
    total = 0
    for start in range(0, len(rows), BATCH):
        awbs = [row["awb_no"] for row in rows[start:start + BATCH]]
        marks = ",".join(["%s"] * len(awbs))
        cursor.execute(f"SELECT COUNT(*) FROM `{table}` WHERE awb_no IN ({marks})", awbs)
        total += cursor.fetchone()[0]
    return total


def insert_rows(connection, rows):
    """Insert new AWBs and skip existing ones. Returns (inserted, skipped).

    Everything is one transaction: if any row fails, nothing is saved.
    """
    table = table_name()
    cursor = connection.cursor()
    if not _table_exists(cursor, table):
        cursor.execute(_create_sql(table))

    columns = ", ".join(NAMES)
    one_row = "(" + ", ".join(["%s"] * len(NAMES)) + ")"
    inserted = 0
    try:
        for start in range(0, len(rows), BATCH):
            batch = rows[start:start + BATCH]
            # awb_no = awb_no leaves an existing row untouched. INSERT IGNORE is
            # not used because it would also hide real data errors.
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
    return inserted, len(rows) - inserted
