"""Offline regression for the one-paper-one-effective-result rule.

Runs entirely against a temporary database (TCR_PMHC_DATA_ROOT is redirected
before importing the backend).  The real working database is opened read-only
only to assert its baseline counts are unchanged.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path("D:/AAA课题")
REAL_DB = REPO / "data" / "inventory" / "gui_curation.sqlite"
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(condition), detail))


def insert_min(conn: sqlite3.Connection, table: str, values: dict) -> None:
    """Insert a row, auto-filling NOT NULL columns that have no default."""
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    for row in info:
        name, declared_type, notnull, default, pk = row[1], str(row[2] or "").upper(), row[3], row[4], row[5]
        if notnull and default is None and not pk and name not in values:
            values[name] = 0 if "INT" in declared_type else ""
    keys = list(values)
    conn.execute(
        f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
        [values[key] for key in keys],
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="extraction-convergence-") as tmp:
        (Path(tmp) / "data" / "inventory").mkdir(parents=True)
        os.environ["TCR_PMHC_ROOT"] = tmp
        os.environ["TCR_PMHC_DATA_ROOT"] = tmp
        sys.path.insert(0, str(REPO / "gui"))
        import agent_backend as ab

        conn = ab.connect()
        cols = {row[1] for row in conn.execute("PRAGMA table_info(candidate_observations)")}
        check("candidate_observations 有 record_status 列", "record_status" in cols)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        check("literature_extraction_attempts 台账表存在", "literature_extraction_attempts" in tables)

        study = "TEST:convergence"

        def add(cid: str, run: str, peptide: str, created: str,
                scope: str = "", triad: bool = False, review: str = "pending") -> None:
            payload = {"peptide_sequence": peptide, "peptide": peptide}
            insert_min(conn, "candidate_observations", {
                "candidate_id": cid, "run_id": run, "study_id": study,
                "data_profile": "peptide_observation", "extraction_status": "completed",
                "payload_json": json.dumps(payload, ensure_ascii=False),
                "evidence_ids": "[]", "review_status": review, "created_at": created,
                "mutation_evidence_scope": scope,
                "mutation_evidence_ids": '["ev-1"]' if triad else "[]",
                "mutation_locator": "table-1/row-2" if triad else "",
                "mutation_quote": "the KRAS G12D peptide" if triad else "",
                "record_status": "active",
            })

        add("old1", "run_old", "SIINFEKL", "2026-11-01T00:00:00", review="published")
        add("old2", "run_old", "GILGFVFTL", "2026-11-01T00:00:01")
        add("old3", "run_old", "NLVPMVATV", "2026-11-01T00:00:02",
            scope="per_peptide", triad=True)
        add("new1", "run_new", "GADGVGKSAL", "2026-12-05T00:00:00",
            scope="per_peptide", triad=True)
        add("new2", "run_new", "VVVGADGVGK", "2026-12-05T00:00:01")
        add("new3", "run_new", "KRWIILGLNK", "2026-12-05T00:00:02")
        insert_min(conn, "literature_candidates", {
            "candidate_id": "TESTCAND", "extraction_status": "pending",
        })
        conn.commit()

        total_before = conn.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0]
        check("fixture 6 行", total_before == 6, f"实际 {total_before}")

        outcome = ab.supersede_study_observations(study, "run_new")
        check("归档旧 run 2 条", outcome["archived_count"] == 2, str(outcome["archived_count"]))
        check("已发布行被保护", outcome["protected_published"] == ["old1"], str(outcome["protected_published"]))
        check("生效行 = 新 run 3 条 + 已发布 1 条", outcome["remaining_active"] == 4,
              str(outcome["remaining_active"]))
        total_after = conn.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0]
        check("归档不删除任何物理行", total_after == total_before, f"{total_before} -> {total_after}")

        active = ab.list_candidate_observations(study_id=study)
        all_rows = ab.list_candidate_observations(study_id=study, include_superseded=True)
        check("审核队列默认只含生效行", len(active) == 4, str(len(active)))
        check("include_superseded 可查全部", len(all_rows) == 6, str(len(all_rows)))

        try:
            ab.review_candidate_observation("old2", "approved", reviewer="test")
            rejected = False
        except PermissionError:
            rejected = True
        check("归档行不能进入审核", rejected)

        cohort = ab.list_mutation_mapping_observations()
        check("逐条映射队列只算生效行", len(cohort) == 1 and cohort[0]["observation_id"] == "new1",
              str([item["observation_id"] for item in cohort]))
        funnel = ab.mutation_mapping_funnel()
        eligible = funnel["tables"]["candidate_observations"]["eligible"]
        check("证据漏斗只算生效行", eligible == 1, str(eligible))

        ab.deduplicate_peptide_candidates(conn, study)
        conn.commit()
        dedup_total = conn.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0]
        check("去重合并不删除归档历史", dedup_total == total_before, f"{total_before} -> {dedup_total}")

        ab.record_extraction_attempt(
            "TESTCAND", study_id=study, run_id="run_new", status="completed",
            observation_count=3, model="test-model",
        )
        attempt = ab.latest_extraction_attempt("TESTCAND")
        check("台账记录可查询", bool(attempt) and attempt["status"] == "completed",
              str(attempt and attempt["status"]))
        ab.mark_candidate_extraction_status("TESTCAND", "completed")
        queued = conn.execute(
            "SELECT candidate_id FROM literature_candidates "
            "WHERE COALESCE(extraction_status,'pending') IN ('pending','failed','paused') "
            "AND candidate_id NOT IN (SELECT candidate_id FROM literature_extraction_attempts "
            "WHERE status IN ('completed','no_observation'))"
        ).fetchall()
        check("已处理文献不再进入队列", all(row[0] != "TESTCAND" for row in queued))

        spec = importlib.util.spec_from_file_location(
            "batch_v2", REPO / "scripts" / "run_agent_training_batch_v2.py",
        )
        batch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(batch)
        check("批量脚本判定已处理", batch._already_processed("TESTCAND"))

        restored = ab.restore_archived_observations(["old2"])
        check("失败可精确恢复归档行", restored == 1, str(restored))

        conn.close()

    real = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    try:
        total = real.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0]
        scoped = real.execute(
            "SELECT COUNT(*) FROM candidate_observations "
            "WHERE COALESCE(mutation_evidence_scope,'')<>''"
        ).fetchone()[0]
        check("真实库候选观察仍为 416 条", total == 416, str(total))
        check("真实库作用域非空仍为 6 条", scoped == 6, str(scoped))
    finally:
        real.close()

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    print(f"\n{passed}/{len(CHECKS)} PASS")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
