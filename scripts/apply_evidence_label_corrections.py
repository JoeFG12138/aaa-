"""Apply narrowly scoped, evidence-backed peptide-origin corrections.

This script is intentionally conservative.  It only updates records whose
saved evidence contains both the peptide variant and the paper's explicit
origin mechanism.  It does not classify records with a sequence mismatch or
generic non-canonical wording.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


TARGET_STUDY = "ARCHIVE:lit_7edddbbfadd918e7"
TARGET_SEQUENCES = {"SIINWEKL", "SIINAEKL", "SIINFWKL"}
MECHANISM_EVIDENCE = [
    "ev_213b0c0d6a655ba9",
    "ev_b0fbe2be9fe83725",
    "ev_ce07bfc54492b713",
]
MECHANISM_QUOTE = (
    "We call these W>F peptides ‘substitutants’ to distinguish them from genetically encoded mutants."
)


def main() -> int:
    conn = agent_backend.connect()
    changed = []
    try:
        evidence = conn.execute(
            "SELECT evidence_id, locator, quote FROM evidence_items "
            "WHERE study_id=? AND evidence_id IN (?,?,?)",
            (TARGET_STUDY, *MECHANISM_EVIDENCE),
        ).fetchall()
        evidence_by_id = {str(row["evidence_id"]): row for row in evidence}
        if len(evidence_by_id) != len(MECHANISM_EVIDENCE):
            raise RuntimeError("来源机制证据不完整，未执行修正")
        normalized_quote = re.sub(r"\s+", " ", MECHANISM_QUOTE).strip()
        if not any(normalized_quote in re.sub(r"\s+", " ", str(row["quote"] or "")).strip() for row in evidence):
            raise RuntimeError("来源机制原文无法核对，未执行修正")

        rows = conn.execute(
            "SELECT candidate_id, payload_json, provisional_class, classification_version "
            "FROM candidate_observations WHERE study_id=? AND data_profile='peptide_observation'",
            (TARGET_STUDY,),
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            sequence = "".join(str(payload.get("peptide_sequence") or payload.get("peptide") or "").split()).upper()
            if sequence not in TARGET_SEQUENCES:
                continue
            old = str(row["provisional_class"] or payload.get("provisional_class") or "")
            if old == "protein_specific_modification" and str(row["classification_version"] or "") == "v3-evidence-correction":
                continue
            locator = "; ".join(dict.fromkeys(str(item["locator"] or "") for item in evidence if item["locator"]))
            evidence_ids = list(MECHANISM_EVIDENCE)
            payload.update({
                "provisional_class": "protein_specific_modification",
                "classification_status": "pending",
                "classification_basis": "direct",
                "classification_confidence": "high",
                "classification_evidence_ids": evidence_ids,
                "classification_locator": locator,
                "classification_quote": MECHANISM_QUOTE,
                "classification_rationale": (
                    "原文将该SIINFEKL变体放在W>F substitutant实验中，并明确说明substitutants与遗传编码突变不同；"
                    "因此按分类规则归入蛋白质特异性/非遗传性修饰。"
                ),
                "classification_version": "v3-evidence-correction",
                "source_class_agent_uncertainty": "原文明确支持替代解码机制；未将其解释为基因组点突变。",
            })
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?, provisional_class=?, "
                "classification_status=?, classification_basis=?, classification_confidence=?, "
                "classification_evidence_ids=?, classification_locator=?, classification_quote=?, "
                "classification_rationale=?, classification_version=? WHERE candidate_id=?",
                (
                    json.dumps(payload, ensure_ascii=False), "protein_specific_modification", "pending", "direct", "high",
                    json.dumps(evidence_ids, ensure_ascii=False), locator, MECHANISM_QUOTE,
                    payload["classification_rationale"], "v3-evidence-correction", row["candidate_id"],
                ),
            )
            changed.append({"candidate_id": row["candidate_id"], "sequence": sequence, "old": old})
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"study_id": TARGET_STUDY, "changed": changed}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
