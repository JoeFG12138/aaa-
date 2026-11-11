"""Make Chong 2020 source certainty explicit without changing peptide classes."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "inventory" / "gui_curation.sqlite"
STUDY_ID = "LOCAL:Chong_2020_noncanonical_peptides_NatCommun.pdf"
RUN_ID = "run_94137e204f1b7bc9"


def main() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    rows = conn.execute(
        "SELECT candidate_id,payload_json FROM candidate_observations "
        "WHERE study_id=? AND data_profile='peptide_observation' ORDER BY candidate_id",
        (STUDY_ID,),
    ).fetchall()
    if len(rows) != 40:
        raise RuntimeError(f"Expected 40 retained Chong observations, found {len(rows)}")
    changed = 0
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            if not isinstance(payload, dict):
                payload = {}
            status = "confirmed" if str(payload.get("source_gene") or "").strip() else "undetermined"
            status_zh = "来源已确定" if status == "confirmed" else "来源未确定"
            old = {"source_status": payload.get("source_status"), "source_status_zh": payload.get("source_status_zh")}
            payload["source_status"] = status
            payload["source_status_zh"] = status_zh
            payload["extraction_status"] = "completed"
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?,extraction_status='completed' WHERE candidate_id=?",
                (json.dumps(payload, ensure_ascii=False), row["candidate_id"]),
            )
            if old != {"source_status": status, "source_status_zh": status_zh}:
                audit_id = f"audit_chong2020_{row['candidate_id']}_source_status"
                conn.execute(
                    "INSERT OR IGNORE INTO audit_log(audit_id,entity_type,entity_id,field_name,old_value,new_value,reason,evidence_ids,run_id,actor,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        audit_id, "candidate_observation", row["candidate_id"], "source_status",
                        json.dumps(old, ensure_ascii=False),
                        json.dumps({"source_status": status, "source_status_zh": status_zh}, ensure_ascii=False),
                        "将逐肽来源确定性与抽取完成状态分开保存；不改变肽序列或分类。", "[]",
                        RUN_ID, "Codex evidence curation", now,
                    ),
                )
                changed += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"Updated source status on {len(rows)} Chong 2020 observations; changed {changed} records.")


if __name__ == "__main__":
    main()
