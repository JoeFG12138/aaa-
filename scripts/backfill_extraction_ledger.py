"""Backfill queue state + attempt ledger for papers already extracted.

Historically the batch script never wrote ``extraction_status`` back and
``agent_runs`` has no paper identifier, so papers that were processed (or
returned zero observations) still look "pending" to the queue builder.  This
script closes that gap for every paper that has an effective observation.

Usage:
  python scripts/backfill_extraction_ledger.py            # dry-run
  python scripts/backfill_extraction_ledger.py --apply    # write
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO = Path("D:/AAA课题")
sys.path.insert(0, str(REPO / "gui"))
import agent_backend as ab  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    conn = ab.connect()
    try:
        studies = conn.execute(
            "SELECT DISTINCT c.study_id, MAX(c.run_id) AS run_id, MAX(c.created_at) AS latest, "
            "COUNT(*) AS n "
            "FROM candidate_observations c "
            "WHERE COALESCE(c.record_status,'active')='active' "
            "AND c.data_profile='peptide_observation' AND c.extraction_status='completed' "
            "GROUP BY c.study_id"
        ).fetchall()
        report: dict = {
            "generated_at": ab.utc_now(),
            "applied": bool(args.apply),
            "studies": len(studies),
            "matched": [], "unmatched": [], "updated": 0, "ledger_rows": 0,
        }
        for row in studies:
            study_id = str(row["study_id"] or "")
            candidate_id = ""
            if study_id.startswith("ARCHIVE:"):
                candidate_id = study_id[len("ARCHIVE:"):]
            if not candidate_id:
                report["unmatched"].append(study_id)
                continue
            found = conn.execute(
                "SELECT candidate_id, extraction_status FROM literature_candidates WHERE candidate_id=?",
                (candidate_id,),
            ).fetchone()
            if not found:
                report["unmatched"].append(study_id)
                continue
            state = str(found["extraction_status"] or "pending").strip().lower()
            entry = {
                "study_id": study_id, "candidate_id": candidate_id,
                "observations": int(row["n"]), "previous_state": state,
                "run_id": str(row["run_id"] or ""),
            }
            report["matched"].append(entry)
            if args.apply:
                if state not in {"completed", "no_observation"}:
                    conn.execute(
                        "UPDATE literature_candidates SET extraction_status='completed' WHERE candidate_id=?",
                        (candidate_id,),
                    )
                    report["updated"] += 1
                attempt_id = ab.stable_id("extraction_attempt", f"backfill|{row['run_id']}|{candidate_id}")
                conn.execute(
                    "INSERT OR REPLACE INTO literature_extraction_attempts "
                    "(attempt_id,candidate_id,study_id,run_id,status,observation_count,model,prompt_version,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (attempt_id, candidate_id, study_id, str(row["run_id"] or ""), "completed",
                     int(row["n"]), "backfill", "historical", ab.utc_now()),
                )
                report["ledger_rows"] += 1
        if args.apply:
            conn.commit()
    finally:
        conn.close()

    out = REPO / "data" / "inventory" / f"extraction_ledger_backfill_{datetime.now():%Y%m%d}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"有生效观察的文献: {report['studies']} 篇；可映射 candidate_id: {len(report['matched'])} 篇；"
          f"无法映射: {len(report['unmatched'])} 篇")
    print(f"状态回填: {report['updated']} 篇；台账写入: {report['ledger_rows']} 条")
    if report["unmatched"]:
        print("无法映射的 study_id（多为 LOCAL:/PMID: 导入记录，不影响队列）:")
        for item in report["unmatched"][:10]:
            print("  " + item)
    print(f"报告: {out}")
    if not args.apply:
        print("dry-run，未写入；加 --apply 执行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
