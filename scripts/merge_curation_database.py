"""Merge a preserved workbench runtime database into a current runtime.

The native build keeps the writable SQLite database beside the executable.
This utility restores rows from an older runtime without replacing newer
rows, which is important when a rebuild produced a fresh database but the
user's previous candidate observations still live in an older build.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import time
from pathlib import Path


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def table_columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [
        str(row[1])
        for row in conn.execute(
            f"PRAGMA {schema}.table_info({quote_identifier(table)})"
        ).fetchall()
    ]


def merge_one(target: Path, source: Path) -> dict[str, object]:
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = target.with_name(f"{target.name}.before_restore_{stamp}.bak")
    if target.exists():
        shutil.copy2(target, backup)

    conn = sqlite3.connect(target)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("ATTACH DATABASE ? AS old", (str(source),))
    target_tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table'"
        ).fetchall()
    }
    source_tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM old.sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    inserted: dict[str, int] = {}
    skipped: dict[str, str] = {}
    for table in source_tables:
        if table not in target_tables:
            skipped[table] = "target table missing"
            continue
        source_cols = set(table_columns(conn, "old", table))
        target_cols = table_columns(conn, "main", table)
        common = [column for column in target_cols if column in source_cols]
        if not common:
            skipped[table] = "no common columns"
            continue
        columns = ", ".join(quote_identifier(column) for column in common)
        try:
            before = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM main.{quote_identifier(table)}"
                ).fetchone()[0]
            )
            conn.execute(
                f"INSERT OR IGNORE INTO main.{quote_identifier(table)} ({columns}) "
                f"SELECT {columns} FROM old.{quote_identifier(table)}"
            )
            after = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM main.{quote_identifier(table)}"
                ).fetchone()[0]
            )
            inserted[table] = after - before
        except sqlite3.Error as exc:
            skipped[table] = str(exc)
    conn.commit()
    conn.execute("DETACH DATABASE old")
    conn.close()
    return {"target": str(target), "backup": str(backup), "inserted": inserted, "skipped": skipped}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="preserved database to restore from")
    parser.add_argument("targets", nargs="+", type=Path, help="current databases to merge")
    args = parser.parse_args()
    source = args.source.resolve()
    if not source.exists():
        raise SystemExit(f"source database does not exist: {source}")
    for target in args.targets:
        target = target.resolve()
        if target == source:
            raise SystemExit("source and target must be different")
        result = merge_one(target, source)
        print(result)


if __name__ == "__main__":
    main()
