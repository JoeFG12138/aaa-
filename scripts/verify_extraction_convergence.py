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
        run_cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_runs)")}
        check("agent_runs 有显式 study_id 列", "study_id" in run_cols)
        linked_run = ab.create_run(
            "extract_candidate_fields", "test", "provider", "model", "scope",
            study_id="TEST:run-link",
        )
        linked = conn.execute("SELECT study_id FROM agent_runs WHERE run_id=?", (linked_run,)).fetchone()
        check("create_run 写入 study_id", bool(linked) and linked[0] == "TEST:run-link",
              str(linked and linked[0]))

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
        check("权威 run 自动切到已发布行", outcome["keep_adjusted_to_published"] == "run_old",
              str(outcome.get("keep_adjusted_to_published")))
        check("归档非权威 run 3 条", outcome["archived_count"] == 3, str(outcome["archived_count"]))
        check("生效行只含已发布 run 3 条", outcome["remaining_active"] == 3,
              str(outcome["remaining_active"]))
        total_after = conn.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0]
        check("归档不删除任何物理行", total_after == total_before, f"{total_before} -> {total_after}")

        active = ab.list_candidate_observations(study_id=study)
        all_rows = ab.list_candidate_observations(study_id=study, include_superseded=True)
        check("审核队列默认只含生效行", len(active) == 3, str(len(active)))
        check("include_superseded 可查全部", len(all_rows) == 6, str(len(all_rows)))

        try:
            ab.review_candidate_observation("new1", "approved", reviewer="test")
            rejected = False
        except PermissionError:
            rejected = True
        check("归档行不能进入审核", rejected)

        cohort = ab.list_mutation_mapping_observations()
        check("逐条映射队列只算生效行", len(cohort) == 1 and cohort[0]["observation_id"] == "old3",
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

        restored = ab.restore_archived_observations(["new1"])
        check("失败可精确恢复归档行", restored == 1, str(restored))

        # --- regressions found by the 2026-12-07 audit ---
        check("肽序列去空白归一化", ab._peptide_candidate_key("SIIN FEKL") == "SIINFEKL",
              repr(ab._peptide_candidate_key("SIIN FEKL")))

        audit_study = "TEST:dedup-triad"
        for cid, run, created, scope, triad, review in (
            ("d_old", "d_run_old", "2026-01-01T00:00:00", "per_peptide", True, "pending"),
            ("d_new", "d_run_new", "2026-02-01T00:00:00", "", False, "approved"),
        ):
            insert_min(conn, "candidate_observations", {
                "candidate_id": cid, "run_id": run, "study_id": audit_study,
                "data_profile": "peptide_observation", "extraction_status": "completed",
                "payload_json": json.dumps({
                    "peptide_sequence": "SIINFEKL", "peptide": "SIINFEKL",
                    "mutation_evidence_scope": scope,
                }, ensure_ascii=False),
                "evidence_ids": "[]", "review_status": review, "created_at": created,
                "mutation_evidence_scope": scope,
                "mutation_evidence_ids": '["ev-dedup"]' if triad else "[]",
                "mutation_locator": "fig-2/row-3" if triad else "",
                "mutation_quote": "KRAS G12D -> SIINFEKL" if triad else "",
            })
        conn.commit()
        ab.deduplicate_peptide_candidates(conn, audit_study)
        dedup_row = conn.execute(
            "SELECT mutation_evidence_scope,mutation_evidence_ids,mutation_locator,"
            "mutation_quote,payload_json FROM candidate_observations WHERE study_id=?",
            (audit_study,),
        ).fetchone()
        dedup_payload = json.loads(dedup_row["payload_json"])
        check("去重后 scope 列与 payload 一致",
              dedup_row["mutation_evidence_scope"] == dedup_payload.get("mutation_evidence_scope") == "per_peptide",
              str(dedup_row["mutation_evidence_scope"]))
        check("去重后三要件来自同一行",
              "ev-dedup" in dedup_row["mutation_evidence_ids"]
              and dedup_row["mutation_locator"] == "fig-2/row-3",
              str(tuple(dedup_row)[:4]))
        check("去重归档重复行而不物理删除",
              conn.execute("SELECT COUNT(*) FROM candidate_observations "
                           "WHERE study_id=? AND record_status='superseded'",
                           (audit_study,)).fetchone()[0] == 1
              and conn.execute("SELECT COUNT(*) FROM candidate_observations "
                               "WHERE study_id=?", (audit_study,)).fetchone()[0] == 2)

        stage_study = "TEST:rehuman"
        insert_min(conn, "agent_runs", {"run_id": "r_rehuman", "status": "completed", "output_json": "{}"})
        insert_min(conn, "studies", {"study_id": stage_study, "updated_at": "2026-01-01T00:00:00"})
        conn.commit()
        proposal = [{"entity_id": "e1", "field_name": "peptide_sequence",
                     "proposed_value": "GILGFVFTL", "locator": "fig-1",
                     "evidence_ids": ["ev-human"]}]
        human_id = ab.stage_candidate_observations("r_rehuman", stage_study, proposal)[0]
        conn.execute(
            "UPDATE candidate_observations SET review_status='approved',confirmed_class='point_mutation',"
            "classification_status='approved',classification_evidence_ids='[\"ev-human\"]',"
            "classification_locator='fig-1' WHERE candidate_id=?", (human_id,),
        )
        conn.commit()
        ab.stage_candidate_observations("r_rehuman", stage_study, proposal)
        human_row = conn.execute(
            "SELECT review_status,confirmed_class,classification_status,record_status "
            "FROM candidate_observations WHERE candidate_id=?", (human_id,),
        ).fetchone()
        check("同 run 重新 staging 不覆盖人工确认",
              tuple(human_row)[:3] == ("approved", "point_mutation", "approved"), str(tuple(human_row)))

        rollback_study = "TEST:rollback"
        for cid, run in (("rb_old", "rb_run_old"), ("rb_new", "rb_run_new")):
            insert_min(conn, "candidate_observations", {
                "candidate_id": cid, "run_id": run, "study_id": rollback_study,
                "data_profile": "peptide_observation", "extraction_status": "completed",
                "payload_json": json.dumps({"peptide": cid}, ensure_ascii=False),
                "evidence_ids": "[]", "review_status": "pending",
                "created_at": "2026-03-01T00:00:00",
            })
        conn.commit()
        ab.supersede_study_observations(rollback_study, "rb_run_new")
        ab.restore_archived_observations(["rb_old"], study_id=rollback_study)
        active_runs = conn.execute(
            "SELECT COUNT(DISTINCT run_id) FROM candidate_observations "
            "WHERE study_id=? AND COALESCE(record_status,'active')='active'", (rollback_study,),
        ).fetchone()[0]
        check("回滚不会让两个 run 同时生效", active_runs == 1, str(active_runs))

        insert_min(conn, "literature_candidates", {
            "candidate_id": "RETRYTEST", "extraction_status": "failed",
            "source": "test_retry", "external_id": "RETRYTEST",
        })
        # A restored legacy observation must not make a failed rerun look done.
        insert_min(conn, "agent_runs", {
            "run_id": "retry_legacy_run", "status": "completed", "output_json": "{}",
        })
        insert_min(conn, "candidate_observations", {
            "candidate_id": "retry_legacy_obs", "run_id": "retry_legacy_run",
            "study_id": "ARCHIVE:RETRYTEST", "data_profile": "peptide_observation",
            "extraction_status": "completed", "payload_json": "{}", "evidence_ids": "[]",
            "review_status": "pending", "created_at": "2026-01-01T00:00:00",
        })
        conn.commit()
        ab.record_extraction_attempt("RETRYTEST", run_id="retry_ok", status="completed")
        ab.record_extraction_attempt("RETRYTEST", run_id="retry_bad", status="failed")
        check("最新尝试失败时仍可重试", not batch._already_processed("RETRYTEST"))
        check("失败状态不被历史观察顶回已处理", not batch._already_processed("RETRYTEST"))
        ab.record_extraction_attempt("RETRYTEST", run_id="retry_ok2", status="no_observation")
        check("最新尝试终态时不再入队", batch._already_processed("RETRYTEST"))
        queue_sql = (
            "SELECT candidate_id FROM literature_candidates "
            "WHERE COALESCE(extraction_status,'pending') IN ('pending','failed','paused') "
            "AND candidate_id NOT IN ("
            "SELECT a.candidate_id FROM literature_extraction_attempts a "
            "WHERE a.status IN ('completed','no_observation') "
            "AND a.rowid=(SELECT MAX(b.rowid) FROM literature_extraction_attempts b "
            "WHERE b.candidate_id=a.candidate_id))"
        )
        queued_after = {row[0] for row in conn.execute(queue_sql).fetchall()}
        check("队列按最新尝试判断是否出队", "RETRYTEST" not in queued_after)

        spec_conv = importlib.util.spec_from_file_location(
            "converge", REPO / "scripts" / "converge_multi_run_observations.py",
        )
        converge = importlib.util.module_from_spec(spec_conv)
        spec_conv.loader.exec_module(converge)
        score_study = "TEST:score"
        for cid, run, scope, triad, n in (
            ("s_g1", "s_run_group", "group_level", False, 1),
            ("s_g2", "s_run_group", "group_level", False, 2),
            ("s_p1", "s_run_mapping", "per_peptide", True, 3),
        ):
            insert_min(conn, "candidate_observations", {
                "candidate_id": cid, "run_id": run, "study_id": score_study,
                "data_profile": "peptide_observation", "extraction_status": "completed",
                "payload_json": json.dumps({"peptide": cid}, ensure_ascii=False),
                "evidence_ids": "[]", "review_status": "pending",
                "created_at": f"2026-04-0{n}T00:00:00",
                "mutation_evidence_scope": scope,
                "mutation_evidence_ids": '["ev-s"]' if triad else "[]",
                "mutation_locator": "fig-3" if triad else "",
                "mutation_quote": "mapped" if triad else "",
            })
        conn.commit()
        scores = converge._run_scores(conn, score_study)
        check("收敛优先选真正可映射的 run",
              bool(scores) and scores[0]["run_id"] == "s_run_mapping",
              str([(item["run_id"], item["mapping_ready"]) for item in scores]))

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
