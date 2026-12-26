"""A merge restore's copy of a table that references no numbered table, column by column name.

``durability.numbered_rows`` merges the tables whose rows are keyed by number, and the tables that
reference them. Every other table of an attached archive (``src``) is copied into the live file
(``main``) here, by the names of its columns, so an archive taken before a column was added still
merges. Every name put in a statement is read from the live schema, never from the archive's.
"""

from __future__ import annotations

import string

from personalclaw.sqlite_compat import sqlite3

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _folded(name: object) -> str:
    """Column *name* as SQLite compares two names: without case for the ASCII letters only, so
    ``Straße`` and ``STRASSE`` stay two names, as they are two columns there."""
    return str(name).translate(_ASCII_LOWER)


def by_name_insert(conn: "sqlite3.Connection", table: str) -> str:
    """The copy of the rows of *table*, a table that references no numbered table, from the
    attached archive, each column by its name (``snapshot._merge_sqlite_attach``).

    An archive taken before a column was added lacks it, and its rows come in with that column's
    default or NULL, as the upgrade leaves the live file's own rows. A ``SELECT *`` copy failed on
    the count instead, so a merge restore of any older archive skipped the table: every source and
    library item of a knowledge library from before ``sources.listed`` and ``items.source_listed``.
    Names compare as SQLite compares them (:func:`_folded`), in the live schema's order and
    spelling, each one quoted. When the archive has a column the live table lacks, or the live
    table needs a value the archive cannot give (a ``NOT NULL`` column with no default), this
    raises as the ``SELECT *`` copy did, and the table is skipped and named.
    """
    live = conn.execute(f'PRAGMA main.table_info("{table}")').fetchall()
    there = {_folded(r[1]) for r in conn.execute(f'PRAGMA src.table_info("{table}")')}
    here = {_folded(r[1]) for r in live}
    if not there <= here:
        raise sqlite3.OperationalError(f"{table} has columns in the archive this build lacks")
    if any(r[3] and r[4] is None for r in live if _folded(r[1]) not in there):
        raise sqlite3.OperationalError(f"{table} needs a column the archive lacks")
    names = ", ".join(
        '"' + str(r[1]).replace('"', '""') + '"' for r in live if _folded(r[1]) in there
    )
    return f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM src."{table}"'
