#!/usr/bin/env python3
"""Audit SQLite foreign keys, separating real orphans from intentional soft refs.

The workbench deliberately stores external identifiers (DOI:/PMID:/LOCAL:
study ids), historical TEST/DEBUG rows and seed-only search ids without a
parent row.  A blanket ``PRAGMA foreign_keys=ON`` would therefore reject
valid writes.  Run this script before enabling enforcement with
``TCR_PMHC_ENFORCE_FOREIGN_KEYS=1``.

Usage:
    python scripts/audit_foreign_keys.py
    python scripts/audit_foreign_keys.py --db path/to/gui_curation.sqlite

Exit code 0 = no real orphans; 1 = real orphans found; 2 = DB error.

Note: with TCR_PMHC_ENFORCE_FOREIGN_KEYS=1, offline regressions that insert
intentionally dangling fixtures (e.g. verify_extraction_convergence.py uses
run_old / published rows without parents) must be run with the flag OFF.
The production flow itself works in both modes once this audit is clean.
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

# Patterns whose ids are soft references by design, not missing parents.
SOFT_REF_PATTERNS = (
    re.compile(r"^(DOI|PMID|LOCAL|ARCHIVE|PMID|PMCID):", re.IGNORECASE),
    re.compile(r"^(TEST|DEBUG|MANUAL|CLASSIFIER|ARCHIVE)[_:]", re.IGNORECASE),
    re.compile(r"^(test-|run_test|run_compact_real_test|debug)", re.IGNORECASE),
)


def is_soft_reference(value: object) -> bool:
    return isinstance(value, str) and any(p.match(value) for p in SOFT_REF_PATTERNS)


def audit(db_path: Path) -> int:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        real_orphans: list[tuple[str, str, int]] = []
        soft_orphans: list[tuple[str, str, int]] = []
        for table in tables:
            fks = conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall()
            if not fks:
                continue
            for fk in fks:
                child_col, parent, parent_col = fk[3], fk[2], fk[4]
                rows = conn.execute(
                    f'SELECT c."{child_col}" AS val, COUNT(*) AS n FROM "{table}" c '
                    f'WHERE c."{child_col}" IS NOT NULL AND NOT EXISTS '
                    f'(SELECT 1 FROM "{parent}" p WHERE p."{parent_col}"=c."{child_col}") '
                    f'GROUP BY c."{child_col}"'
                ).fetchall()
                for row in rows:
                    value, count = row["val"], int(row["n"])
                    bucket = soft_orphans if is_soft_reference(value) else real_orphans
                    bucket.append((f"{table}.{child_col}", str(value), count))

        print(f"Database: {db_path}")
        print(f"Tables checked: {len(tables)}")
        print()
        print(f"[designated soft references] {len(soft_orphans)} distinct ids "
              f"({sum(n for _, _, n in soft_orphans)} rows) - allowed")
        for relation, value, count in soft_orphans[:20]:
            print(f"  SOFT  {relation} = {value!r} x{count}")
        if len(soft_orphans) > 20:
            print(f"  ... {len(soft_orphans) - 20} more")

        print()
        if real_orphans:
            print(f"[REAL ORPHANS] {len(real_orphans)} distinct ids "
                  f"({sum(n for _, _, n in real_orphans)} rows) - MUST FIX")
            for relation, value, count in real_orphans:
                print(f"  ORPHAN {relation} = {value!r} x{count}")
            return 1
        print("[REAL ORPHANS] none")
        print()
        print("Safe to enable: TCR_PMHC_ENFORCE_FOREIGN_KEYS=1")
        return 0
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_db = (
        Path(__file__).resolve().parents[1]
        / "data" / "inventory" / "gui_curation.sqlite"
    )
    parser.add_argument("--db", type=Path, default=default_db)
    args = parser.parse_args()
    if not args.db.exists():
        print(f"ERROR: database not found: {args.db}", file=sys.stderr)
        return 2
    try:
        return audit(args.db.resolve())
    except sqlite3.Error as exc:
        print(f"ERROR: SQLite failure: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
