"""Rebuild candidate_observations after the temp regression test wiped the table.

Incident: ``temp/test_local_query_contract.py`` connected to the working DB
(``backend.connect()`` with no isolated TCR_PMHC_DATA_ROOT) and executed
``DELETE FROM candidate_observations`` before inserting 8 fixture rows.

Recovery strategy (deliberately conservative):
  * The reviewed 2026-11-10 backup supplies the complete historical rows,
    including review state and manual edits.  Rows are inserted with
    ``INSERT OR IGNORE`` so they never displace rebuilt rows.
  * Only runs started after that backup are replayed.  ``agent_runs.output_json``
    keeps the full proposal list for each real extraction run and
    ``candidate_id`` is a deterministic hash of ``run_id|entity_id``, so
    ``stage_candidate_observations`` recreates the exact IDs, including the
    mutation evidence scope fields introduced on 2026-12-05.
  * Fixture rows (``page-%``) inserted by the test are removed.

Default mode is a dry run on an isolated copy.  ``--apply`` writes the working
database; a damaged-state backup is kept at
``gui_curation.sqlite.damaged_20261205_1712.bak``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

REPO = Path("D:/AAA课题")
REAL_DB = REPO / "data/inventory/gui_curation.sqlite"
DAMAGED_BAK = REPO / "data/inventory/gui_curation.sqlite.damaged_20261205_1712.bak"
REVIEW_BAK = REPO / "data/inventory/gui_curation.sqlite.before_non_taxonomy_reclass_20261110_081433.bak"
TEST_ROOT = REPO / "temp/restore_root"
REAL_SCOPE_PREFIXES = ("PMID:", "ARCHIVE:", "DOI:", "LOCAL:")
BASELINE_CUTOFF = "2026-11-10T03:37:32"
# The 2026-12-05 rerun introduced mutation_evidence_scope.  Replaying these
# last ensures the current run wins over earlier runs of the same paper,
# because later runs replace earlier rows through the table's unique key.
FINAL_REPLAY_RUNS = (
    "run_0b44fe38ad324598", "run_0693f540bca63e08", "run_faf3948ab99a709f",
)
REVIEW_COLUMNS = (
    "review_status", "reviewer", "review_notes", "reviewed_at",
    "confirmed_class", "classification_status",
)


def target_db(apply: bool) -> Path:
    if apply:
        return REAL_DB
    path = TEST_ROOT / "data/inventory/gui_curation.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DAMAGED_BAK, path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    db = target_db(args.apply)
    os.environ["TCR_PMHC_DATA_ROOT"] = str(REPO if args.apply else TEST_ROOT)
    sys.path.insert(0, str(REPO / "gui"))
    import agent_backend as ab

    if str(Path(ab.DB).resolve()) != str(db.resolve()):
        print(f"ABORT: backend DB mismatch: {ab.DB} != {db}", file=sys.stderr)
        return 2

    conn = ab.connect()
    removed = conn.execute(
        "DELETE FROM candidate_observations WHERE candidate_id LIKE 'page-%'"
    ).rowcount
    conn.commit()
    print(f"removed fixture rows: {removed}")

    # 1) Historical baseline: full rows from the reviewed backup.
    bak = sqlite3.connect(f"file:{REVIEW_BAK}?mode=ro", uri=True)
    bak.row_factory = sqlite3.Row
    target_cols = [r[1] for r in conn.execute("PRAGMA table_info(candidate_observations)")]
    bak_cols = [r[1] for r in bak.execute("PRAGMA table_info(candidate_observations)")]
    shared = [c for c in target_cols if c in bak_cols]
    statement = (
        f"INSERT OR IGNORE INTO candidate_observations ({','.join(shared)}) "
        f"VALUES ({','.join('?' for _ in shared)})"
    )
    baseline = 0
    for row in bak.execute("SELECT * FROM candidate_observations"):
        conn.execute(statement, tuple(row[c] for c in shared))
        baseline += 1
    conn.commit()
    bak.close()
    print(f"baseline rows from reviewed backup: {baseline}")

    # 2) Replay only runs started after the backup.
    runs = conn.execute(
        "SELECT run_id,input_scope,output_json,started_at FROM agent_runs "
        "WHERE output_json IS NOT NULL AND output_json <> '' AND started_at > ? "
        "ORDER BY started_at ASC",
        (BASELINE_CUTOFF,),
    ).fetchall()
    replayed_runs = 0
    created = 0
    for row in runs:
        scope = str(row["input_scope"] or "").strip()
        if not scope.startswith(REAL_SCOPE_PREFIXES):
            continue
        try:
            output = json.loads(str(row["output_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        proposals = output.get("proposals") if isinstance(output, dict) else None
        if not isinstance(proposals, list) or not proposals:
            continue
        ids = ab.stage_candidate_observations(str(row["run_id"]), scope, proposals)
        replayed_runs += 1
        created += len(ids)
    print(f"incremental runs replayed: {replayed_runs}, staged candidates: {created}")

    # 3) Replay the scope-aware reruns last so their rows win over earlier
    #    runs of the same paper (later runs replace earlier rows).
    for run_id in FINAL_REPLAY_RUNS:
        if run_id == "run_0b44fe38ad324598":
            # Earlier Lynch runs occupy the same unique keys but carry no
            # mutation scope; remove them so the scope-aware rerun can land.
            conn.execute(
                "DELETE FROM candidate_observations WHERE "
                "study_id='ARCHIVE:lit_801f721fbc1d9480' AND run_id IN "
                "('run_c87620d4e4ae9044','run_447f425514617653')"
            )
            conn.commit()
        row = conn.execute(
            "SELECT input_scope,output_json FROM agent_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if not row or not row["output_json"]:
            continue
        try:
            output = json.loads(str(row["output_json"]))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        proposals = output.get("proposals") if isinstance(output, dict) else None
        if isinstance(proposals, list) and proposals:
            staged = ab.stage_candidate_observations(run_id, str(row["input_scope"] or ""), proposals)
            present = conn.execute(
                "SELECT count(*) FROM candidate_observations WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            print(f"  final replay {run_id}: staged={len(staged)} present={present}")

    # 4) Re-apply review state from the baseline without displacing rows.
    bak = sqlite3.connect(f"file:{REVIEW_BAK}?mode=ro", uri=True)
    bak.row_factory = sqlite3.Row
    assignments = ",".join(f"{c}=?" for c in REVIEW_COLUMNS)
    statement = (
        f"UPDATE candidate_observations SET {assignments} WHERE candidate_id=?"
    )
    reviewed = 0
    for row in bak.execute("SELECT * FROM candidate_observations"):
        values = tuple(row[c] for c in REVIEW_COLUMNS) + (row["candidate_id"],)
        reviewed += conn.execute(statement, values).rowcount
    conn.commit()
    bak.close()
    print(f"review state re-applied to: {reviewed} rows")

    total = conn.execute("SELECT count(*) FROM candidate_observations").fetchone()[0]
    scope_dist = conn.execute(
        "SELECT mutation_evidence_scope,count(*) FROM candidate_observations "
        "WHERE mutation_evidence_scope IS NOT NULL AND mutation_evidence_scope <> '' "
        "GROUP BY mutation_evidence_scope"
    ).fetchall()
    review_dist = conn.execute(
        "SELECT review_status,count(*) FROM candidate_observations GROUP BY review_status"
    ).fetchall()
    fixture_left = conn.execute(
        "SELECT count(*) FROM candidate_observations WHERE candidate_id LIKE 'page-%'"
    ).fetchone()[0]
    print("final total:", total)
    print("scope distribution:", [tuple(r) for r in scope_dist])
    print("review distribution:", [tuple(r) for r in review_dist])
    print("fixture rows left:", fixture_left)
    conn.close()

    scope_count = sum(r[1] for r in scope_dist)
    ok = total >= 400 and fixture_left == 0 and scope_count >= 6
    print("RESULT:", "OK" if ok else "CHECK REQUIRED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
