"""Inspect mutation-evidence scope fields produced by a rerun batch.

Usage: python scripts/inspect_mutation_scope_rerun.py <run_id> [<run_id> ...]
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inventory" / "gui_curation.sqlite"
FIELDS = (
    "mutation_evidence_scope", "mutation_evidence_ids", "mutation_locator",
    "mutation_quote", "mutation_rationale",
)


def main() -> int:
    run_ids = [item.strip() for item in sys.argv[1:] if item.strip()]
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    if not run_ids:
        rows = conn.execute(
            "SELECT run_id,started_at,status FROM agent_runs "
            "WHERE started_at >= date('now','-1 day') ORDER BY started_at DESC LIMIT 8"
        ).fetchall()
        print("No run_id supplied; recent runs:")
        for row in rows:
            print(" ", row["run_id"], row["started_at"], row["status"])
        conn.close()
        return 0
    for run_id in run_ids:
        placeholders = ",".join("?" for _ in FIELDS)
        prop_rows = conn.execute(
            f"SELECT field_name,proposed_value,evidence_ids,locator,rationale "
            f"FROM field_proposals WHERE run_id=? AND field_name IN ({placeholders}) ORDER BY field_name",
            (run_id, *FIELDS),
        ).fetchall()
        obs = conn.execute(
            "SELECT * FROM candidate_observations WHERE run_id=?", (run_id,)
        ).fetchall()
        print(f"\n=== run {run_id} ===")
        print(f"field_proposals with mutation scope: {len(prop_rows)}")
        for row in prop_rows:
            print(f"  {row['field_name']:28s} = {str(row['proposed_value'])[:110]}")
        print(f"candidate_observations: {len(obs)}")
        for row in obs:
            payload = json.loads(row["payload_json"] or "{}")
            peptide = str(payload.get("peptide_sequence") or payload.get("peptide") or "")[:18]
            print(f"  [{peptide}]")
            for field in FIELDS:
                value = row[field] if field in row.keys() else payload.get(field)
                if value not in (None, "", "[]"):
                    print(f"     {field:28s} = {str(value)[:150]}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
