"""Audit persisted Agent plans without executing them."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))

import agent_backend  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="", help="optional SQLite path")
    args = parser.parse_args()
    if args.database:
        agent_backend.DB = Path(args.database).resolve()
    if not agent_backend.DB.exists():
        print(json.dumps({"total": 0, "valid": 0, "invalid": 0, "plans": [], "message": "数据库不存在"}, ensure_ascii=False, indent=2))
        return 0
    uri = f"file:{agent_backend.DB.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        try:
            rows = conn.execute(
                "SELECT plan_id, status, plan_json FROM agent_plans ORDER BY updated_at DESC"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                print(json.dumps({"total": 0, "valid": 0, "invalid": 0, "plans": [], "message": "agent_plans 表不存在"}, ensure_ascii=False, indent=2))
                return 0
            raise
    finally:
        conn.close()

    valid = invalid = 0
    step_rows = {}
    orphan_step_plans = []
    if rows:
        uri = f"file:{agent_backend.DB.resolve().as_posix()}?mode=ro"
        step_conn = sqlite3.connect(uri, uri=True)
        step_conn.row_factory = sqlite3.Row
        try:
            known_plan_ids = {str(row["plan_id"]) for row in rows}
            for row in step_conn.execute(
                "SELECT plan_id, status, COUNT(*) AS count FROM agent_plan_steps GROUP BY plan_id, status"
            ):
                plan_id = str(row["plan_id"])
                step_rows.setdefault(plan_id, {})[str(row["status"])] = int(row["count"])
                if plan_id not in known_plan_ids and plan_id not in orphan_step_plans:
                    orphan_step_plans.append(plan_id)
        except sqlite3.OperationalError:
            step_rows = {}
        finally:
            step_conn.close()
    report = []
    for row in rows:
        plan_id = str(row["plan_id"])
        try:
            plan = json.loads(row["plan_json"] or "{}")
            agent_backend._validate_execution_plan(plan)
            expected_steps = len(plan.get("steps", [])) if isinstance(plan, dict) else 0
            stored_steps = sum(step_rows.get(plan_id, {}).values())
            if expected_steps != stored_steps:
                raise ValueError(f"步骤持久化不完整：计划包含 {expected_steps} 步，数据库保存 {stored_steps} 步")
            valid += 1
            error = ""
        except Exception as exc:  # audit must report every bad historical row
            invalid += 1
            error = str(exc)
        report.append({
            "plan_id": plan_id, "status": row["status"], "valid": not error,
            "error": error, "step_status_counts": step_rows.get(plan_id, {}),
        })

    print(json.dumps({
        "total": len(rows), "valid": valid, "invalid": invalid,
        "orphan_step_plan_ids": orphan_step_plans, "plans": report,
    }, ensure_ascii=False, indent=2))
    return 1 if invalid or orphan_step_plans else 0


if __name__ == "__main__":
    raise SystemExit(main())
