"""Bind the TP53 R175H peptide classification to its exact mutation evidence."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inventory" / "gui_curation.sqlite"
CANDIDATE_ID = "candidate_observation_093f47efa311081e"
EVIDENCE_ID = "ev_3cdb4bd9a4f0842f"
LOCATOR = "PDF page 2; peptide sequence recovery; exact sequence HMTEVVRHC"
QUOTE = "This neoepitope includes the arginine-to-histidine mutation at position 175 (HMTEVVR HC)."


def main() -> int:
    if not DB.is_file():
        raise SystemExit(f"missing database: {DB}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup = DB.with_name(f"{DB.name}.before_hmtevvrhc_evidence_fix_{stamp}.bak")
    shutil.copy2(DB, backup)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT payload_json FROM candidate_observations WHERE candidate_id=?",
        (CANDIDATE_ID,),
    ).fetchone()
    if row is None:
        conn.close()
        raise SystemExit(f"candidate not found: {CANDIDATE_ID}")
    payload = json.loads(row["payload_json"] or "{}")
    payload["classification_evidence_ids"] = [EVIDENCE_ID]
    payload["classification_locator"] = LOCATOR
    payload["classification_quote"] = QUOTE
    payload["classification_rationale"] = (
        "原文明确说明第175位精氨酸被组氨酸替换，且该突变对应肽序列 HMTEVVRHC，"
        "因此归入 point_mutation。"
    )
    conn.execute(
        "UPDATE candidate_observations SET payload_json=?, classification_evidence_ids=?, "
        "classification_locator=?, classification_quote=?, classification_rationale=? "
        "WHERE candidate_id=?",
        (
            json.dumps(payload, ensure_ascii=False),
            json.dumps([EVIDENCE_ID], ensure_ascii=False),
            LOCATOR,
            QUOTE,
            payload["classification_rationale"],
            CANDIDATE_ID,
        ),
    )
    conn.commit()
    conn.close()
    print(json.dumps({
        "status": "applied",
        "candidate_id": CANDIDATE_ID,
        "sequence": "HMTEVVRHC",
        "classification_evidence_ids": [EVIDENCE_ID],
        "classification_locator": LOCATOR,
        "backup": str(backup),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
