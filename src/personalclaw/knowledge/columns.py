"""The knowledge store's column upgrades: a column an older file lacks is added once, however many
processes open that file at the same time."""

from __future__ import annotations

from typing import Any

from personalclaw.sqlite_compat import sqlite3


def add_column(conn: Any, table: str, column: str) -> None:
    """``ALTER TABLE <table> ADD COLUMN <column>``, for an upgrade its caller found owed. Two
    processes opening one older file can both find it owed; the one that comes second gets
    "duplicate column name", which says the upgrade is done, not that it failed."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc).lower():
            raise
