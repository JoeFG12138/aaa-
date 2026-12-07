"""Backfill historical zero-observation extraction runs into the ledger.

Older ``agent_runs`` had no explicit paper column: the batch passed study_id
as ``input_scope``.  A run that found no peptide therefore looked anonymous
and its paper stayed in the extraction queue forever.  This script recovers
the paper link from the run's study_id/input_scope, its output payload,
field proposals and evidence rows, then writes a terminal
``no_observation`` attempt so the queue converges.

These are LEGACY (old tcr_pmhc schema) attempts.  A paper can always be
re-extracted deliberately with ``--force``; this only stops silent re-queueing.

Usage:
  python scripts/backfill_zero_result_runs.py            # dry-run
  python scripts/backfill_zero_result_runs.py --apply     # write ledger + state
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

REPO = Path("D:/AAA课题")
sys.path.insert(0, str(REPO / "gui"))
import agent_backend as ab  # noqa: E402

PMID_RE = re.compile(r"PMID[:：]?\s*(\d{6,10})", re.I)
BARE_PMID_RE = re.compile(r"^\s*(\d{7,9})\s*$")


def _texts(run: dict, payload: dict, proposals: list[str], evidence: list[str]) -> set[str]:
    result: set[str] = set()
    for key in ("study_id", "input_scope", "pmid", "study", "entity_id", "candidate_id"):
        value = run.get(key)
        if isinstance(value, str) and value.strip():
            result.add(value.strip())
    if not isinstance(payload, dict):
        payload = {}
    for key in ("pmid", "study_id", "candidate_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            result.add(value.strip())
    route = payload.get("route")
    if isinstance(route, dict):
        value = route.get("pmid")
        if isinstance(value, str) and value.strip():
            result.add(value.strip())
    needs_review = payload.get("needs_review")
    if isinstance(needs_review, list):
        for item in needs_review:
            if not isinstance(item, dict):
                continue
            for key in ("entity_id", "study_id", "entity", "id"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    result.add(value.strip())
    result.update(text for text in proposals + evidence if text and text.strip())
    return result


def _resolve(texts: set[str], candidates: set[str], pmids: dict[str, str],
             dois: dict[str, str]) -> set[str]:
    found: set[str] = set()
    for text in texts:
        if text.startswith("ARCHIVE:"):
            value = text[len("ARCHIVE:"):].strip()
            if value in candidates:
                found.add(value)
        if text.startswith("PMID:"):
            value = text[len("PMID:"):].strip()
            if value in pmids:
                found.add(pmids[value])
        if text.startswith("DOI:"):
            value = text[len("DOI:"):].strip().lower()
            if value in dois:
                found.add(dois[value])
        for match in PMID_RE.finditer(text):
            if match.group(1) in pmids:
                found.add(pmids[match.group(1)])
        match = BARE_PMID_RE.match(text)
        if match and match.group(1) in pmids:
            found.add(pmids[match.group(1)])
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    conn = ab.connect()  # migrates agent_runs.study_id and backfills from input_scope
    report: dict = {
        "generated_at": ab.utc_now(),
        "applied": bool(args.apply),
        "zero_result_runs": 0,
        "runs_with_paper_link": 0,
        "matched_papers": 0,
        "eligible_papers": 0,
        "ledger_rows": 0,
        "state_updates": 0,
        "entries": [],
    }
    try:
        candidates = {str(r[0]) for r in conn.execute("SELECT candidate_id FROM literature_candidates")}
        pmids = {
            str(r["pmid"]).strip(): str(r["candidate_id"])
            for r in conn.execute(
                "SELECT candidate_id,pmid FROM literature_candidates "
                "WHERE pmid IS NOT NULL AND TRIM(pmid)<>''"
            )
        }
        dois = {
            str(r["doi"]).strip().lower(): str(r["candidate_id"])
            for r in conn.execute(
                "SELECT candidate_id,doi FROM literature_candidates "
                "WHERE doi IS NOT NULL AND TRIM(doi)<>''"
            )
        }
        with_obs = {
            str(r[0]) for r in conn.execute("SELECT DISTINCT run_id FROM candidate_observations")
        }
        runs = [
            dict(r) for r in conn.execute(
                "SELECT run_id,task_type,status,input_scope,study_id,output_json,data_profile "
                "FROM agent_runs WHERE status='completed'"
            )
            if r["run_id"] not in with_obs
            and str(r["task_type"] or "").startswith("extract")
        ]
        report["zero_result_runs"] = len(runs)

        run_ids = [str(r["run_id"]) for r in runs]
        chunks = [run_ids[i:i + 400] for i in range(0, len(run_ids), 400)]
        proposals: dict[str, list[str]] = defaultdict(list)
        evidence: dict[str, list[str]] = defaultdict(list)
        for chunk in chunks:
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT DISTINCT run_id,entity_id FROM field_proposals WHERE run_id IN ({marks})",
                tuple(chunk),
            ):
                if row["entity_id"]:
                    proposals[str(row["run_id"])].append(str(row["entity_id"]))
            for row in conn.execute(
                f"SELECT DISTINCT agent_run_id,study_id FROM evidence_items WHERE agent_run_id IN ({marks})",
                tuple(chunk),
            ):
                if row["study_id"]:
                    evidence[str(row["agent_run_id"])].append(str(row["study_id"]))

        linked: dict[str, set[str]] = defaultdict(set)
        for run in runs:
            try:
                payload = json.loads(str(run.get("output_json") or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            rid = str(run["run_id"])
            texts = _texts(run, payload, proposals.get(rid, []), evidence.get(rid, []))
            found = _resolve(texts, candidates, pmids, dois)
            if found:
                report["runs_with_paper_link"] += 1
            for candidate_id in found:
                linked[candidate_id].add(rid)

        report["matched_papers"] = len(linked)
        for candidate_id, run_ids_for_paper in sorted(linked.items()):
            state = conn.execute(
                "SELECT extraction_status FROM literature_candidates WHERE candidate_id=?",
                (candidate_id,),
            ).fetchone()
            state_value = str((state[0] if state else "") or "pending").strip().lower()
            has_active = conn.execute(
                "SELECT 1 FROM candidate_observations WHERE study_id=? "
                "AND data_profile='peptide_observation' AND extraction_status='completed' "
                "AND COALESCE(record_status,'active')='active' LIMIT 1",
                (f"ARCHIVE:{candidate_id}",),
            ).fetchone()
            ledger_terminal = conn.execute(
                "SELECT 1 FROM literature_extraction_attempts WHERE candidate_id=? "
                "AND status IN ('completed','no_observation') LIMIT 1",
                (candidate_id,),
            ).fetchone()
            if has_active or ledger_terminal or state_value in {"completed", "no_observation"}:
                continue
            report["eligible_papers"] += 1
            run_id = sorted(run_ids_for_paper)[0]
            report["entries"].append({
                "candidate_id": candidate_id,
                "run_id": run_id,
                "previous_state": state_value,
                "all_runs": sorted(run_ids_for_paper),
            })
            if args.apply:
                ab.record_extraction_attempt(
                    candidate_id, study_id=f"ARCHIVE:{candidate_id}", run_id=run_id,
                    status="no_observation", observation_count=0,
                    model="historical-backfill", prompt_version="legacy",
                )
                ab.mark_candidate_extraction_status(candidate_id, "no_observation")
                report["ledger_rows"] += 1
                report["state_updates"] += 1
        if args.apply:
            conn.commit()
    finally:
        conn.close()

    out = REPO / "data" / "inventory" / (
        f"zero_result_backfill_{datetime.now():%Y%m%d}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"抽取类 0 结果 run: {report['zero_result_runs']}；能关联到文献: {report['runs_with_paper_link']}")
    print(f"涉及文献: {report['matched_papers']}；可回填: {report['eligible_papers']}；"
          f"台账 {report['ledger_rows']} 条 / 状态 {report['state_updates']} 篇")
    for entry in report["entries"][:15]:
        print(f"  {entry['candidate_id']}  run={entry['run_id']}  state={entry['previous_state']}")
    print(f"报告: {out}")
    if not args.apply:
        print("dry-run，未写入；加 --apply 执行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
