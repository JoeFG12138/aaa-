#!/usr/bin/env python3
"""Repair the single real FK orphan in peptide_observation_entities.

The orphan entity/link rows reference candidate_observation_15f9dd7fcbf99c0c,
which no longer exists.  Both rows are dangling residuals; this script deletes
them inside one transaction after creating a timestamped backup.

Usage:
    python scripts/repair_peptide_fk_orphan.py --dry-run
    python scripts/repair_peptide_fk_orphan.py --apply
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ORPHAN_PEPTIDE_ID = "peptide_88ca18972b47367d"
ORPHAN_OBSERVATION_KEY = "peptide_observation_3f5f17e8b89fd834"
ORPHAN_CANDIDATE_ID = "candidate_observation_15f9dd7fcbf99c0c"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_db = (
        Path(__file__).resolve().parents[1]
        / "data" / "inventory" / "gui_curation.sqlite"
    )
    parser.add_argument("--db", type=Path, default=default_db)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = args.db.resolve()
    if not db.exists():
        print(f"ERROR: missing database: {db}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(str(db), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        entity = conn.execute(
            "SELECT 1 FROM peptide_observation_entities WHERE peptide_id=?",
            (ORPHAN_PEPTIDE_ID,),
        ).fetchone()
        candidate = conn.execute(
            "SELECT 1 FROM candidate_observations WHERE candidate_id=?",
            (ORPHAN_CANDIDATE_ID,),
        ).fetchone()
        if not entity:
            print("Nothing to repair: orphan entity already absent.")
            return 0
        if candidate:
            print("SKIP: referenced candidate now exists - manual review needed.")
            return 1
        link_count = conn.execute(
            "SELECT COUNT(*) FROM peptide_observation_links WHERE observation_key=?",
            (ORPHAN_OBSERVATION_KEY,),
        ).fetchone()[0]
        print(f"Will delete 1 orphan entity + {link_count} dangling link(s).")
        if not args.apply:
            print("Dry run - no changes. Use --apply to execute.")
            return 0

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = db.with_name(f"{db.name}.bak_{stamp}")
        shutil.copy2(db, backup)
        print(f"Backup created: {backup}")

        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM peptide_observation_links WHERE observation_key=?",
                (ORPHAN_OBSERVATION_KEY,),
            )
            conn.execute(
                "DELETE FROM peptide_observation_entities WHERE peptide_id=?",
                (ORPHAN_PEPTIDE_ID,),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        print("Repair committed.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
