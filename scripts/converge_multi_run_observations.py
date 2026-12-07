"""Converge papers that have several effective extraction runs into one.

Rule (requirements section 9.2): one paper has exactly one EFFECTIVE extraction
result.  Older runs are archived as ``record_status='superseded'`` -- never
deleted -- and stop appearing in the review queue, statistics and export.
Published rows are protected and reported for explicit human migration.

Usage:
  python scripts/converge_multi_run_observations.py              # dry-run report
  python scripts/converge_multi_run_observations.py --apply       # write + backup
  python scripts/converge_multi_run_observations.py --study-id ARCHIVE:lit_xxx

The first run performs the idempotent schema migration (adds record_status and
the attempt ledger).  No data rows are changed in dry-run mode.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

REPO = Path("D:/AAA课题")
sys.path.insert(0, str(REPO / "gui"))
import agent_backend as ab  # noqa: E402

DB_PATH = Path(ab.DB)
REPORT_PATH = REPO / "data" / "inventory" / f"multi_run_convergence_{datetime.now():%Y%m%d}.json"


def _run_scores(conn, study_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT run_id, COUNT(*) AS n, "
        "SUM(CASE WHEN COALESCE(mutation_evidence_scope,'')='per_peptide' "
        "AND COALESCE(mutation_evidence_ids,'') NOT IN ('','[]') "
        "AND TRIM(COALESCE(mutation_locator,''))<>'' "
        "AND TRIM(COALESCE(mutation_quote,''))<>'' THEN 1 ELSE 0 END) AS mapping_ready, "
        "SUM(CASE WHEN COALESCE(mutation_evidence_scope,'')<>'' THEN 1 ELSE 0 END) AS scoped, "
        "SUM(CASE WHEN COALESCE(provisional_class,'')<>'' THEN 1 ELSE 0 END) AS classified, "
        "SUM(CASE WHEN review_status IN ('approved','published') THEN 1 ELSE 0 END) AS human, "
        "MAX(created_at) AS latest "
        "FROM candidate_observations "
        "WHERE study_id=? AND COALESCE(record_status,'active')='active' "
        "AND data_profile='peptide_observation' GROUP BY run_id",
        (study_id,),
    ).fetchall()
    scores = [dict(row) for row in rows]
    # Human decisions win; then a real per-peptide mapping (NOT a pile of
    # group_level rows, which must never be upgraded to a mapping);
    # then classification coverage; recency is only a tie-breaker because
    # the newest rerun can legitimately be worse.
    scores.sort(
        key=lambda item: (
            int(item["human"] or 0), int(item["mapping_ready"] or 0),
            int(item["classified"] or 0), str(item["latest"] or ""),
        ),
        reverse=True,
    )
    return scores


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="actually archive older runs")
    parser.add_argument("--study-id", default="", help="limit to one study_id")
    parser.add_argument("--keep-run", default="", help="override the selected canonical run_id")
    args = parser.parse_args()

    conn = ab.connect()  # idempotent schema migration
    try:
        multi = conn.execute(
            "SELECT study_id, COUNT(DISTINCT run_id) AS runs, COUNT(*) AS rows "
            "FROM candidate_observations "
            "WHERE COALESCE(record_status,'active')='active' "
            "AND data_profile='peptide_observation' "
            "GROUP BY study_id HAVING COUNT(DISTINCT run_id)>1 "
            "ORDER BY runs DESC, study_id",
        ).fetchall()
        papers = [dict(row) for row in multi]
        if args.study_id:
            papers = [row for row in papers if row["study_id"] == args.study_id]

        backup_path = None
        if args.apply:
            backup_path = DB_PATH.with_name(
                f"{DB_PATH.name}.pre_convergence_{datetime.now():%Y%m%d_%H%M%S}.bak"
            )
            shutil.copy2(DB_PATH, backup_path)
        report = {
            "generated_at": ab.utc_now(),
            "applied": bool(args.apply),
            "database": str(DB_PATH),
            "database_backup": str(backup_path) if backup_path else "",
            "papers": [],
            "totals": {"papers": len(papers), "archived": 0, "protected_published": 0},
        }
        for paper in papers:
            study_id = str(paper["study_id"])
            scores = _run_scores(conn, study_id)
            keep = str(args.keep_run or "").strip() or (scores[0]["run_id"] if scores else "")
            entry = {
                "study_id": study_id,
                "runs": int(paper["runs"]),
                "active_rows": int(paper["rows"]),
                "selected_run_id": keep,
                "run_scores": scores,
            }
            if args.apply and keep:
                outcome = ab.supersede_study_observations(study_id, keep)
                entry["archived_count"] = outcome["archived_count"]
                entry["protected_published"] = outcome["protected_published"]
                entry["remaining_active"] = outcome["remaining_active"]
                report["totals"]["archived"] += outcome["archived_count"]
                report["totals"]["protected_published"] += len(outcome["protected_published"])
            report["papers"].append(entry)
    finally:
        conn.close()

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"多 run 文献: {report['totals']['papers']} 篇")
    for entry in report["papers"]:
        print(
            f"  {entry['study_id'][:42]:42} runs={entry['runs']} "
            f"active={entry['active_rows']:3} -> keep {entry['selected_run_id']}"
            + (f" 归档 {entry.get('archived_count', 0)} 条" if args.apply else "  (dry-run)")
        )
        for score in entry["run_scores"][:6]:
            print(
                f"      {score['run_id']}  n={score['n']:2} mapping={score['mapping_ready']:2} "
                f"scoped={score['scoped']:2} classified={score['classified']:2} "
                f"human={score['human']} latest={score['latest']}"
            )
    print(f"归档合计: {report['totals']['archived']}；保留已发布行: {report['totals']['protected_published']}")
    print(f"报告: {REPORT_PATH}")
    if not args.apply:
        print("这是 dry-run，未改动任何数据行；加 --apply 才会写入并自动备份数据库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
