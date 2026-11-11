"""Correct candidate-specific source labels for one reviewed paper.

The source pass for this paper selected a broad non-canonical discussion block
alongside Table 1.  The seven rows below have direct Table 1 evidence linking
each peptide to a named canonical protein; keep that row as the sole class
evidence so the classifier does not learn the paper-level discussion label.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


STUDY_ID = "ARCHIVE:lit_61048e18b7a173bd"
TABLE_EVIDENCE_ID = "ev_46f10f6e388f385b"
TARGETS = {
    "GTATLRLVK": "PMEL",
    "HEAPAFLPW": "TYR",
    "MEVDPIGHLY": "MAGEA3",
    "KVNPNGHTY": "MAGEB2",
    "EVDPIGHLY": "MAGEA3",
    "MPREDAHF": "MLANA",
    "GVYAGREHFVY": "MAGEC2",
}


def main() -> int:
    conn = agent_backend.connect()
    changed: list[dict[str, str]] = []
    try:
        evidence_row = conn.execute(
            "SELECT evidence_id, locator, quote FROM evidence_items "
            "WHERE study_id=? AND evidence_id=?",
            (STUDY_ID, TABLE_EVIDENCE_ID),
        ).fetchone()
        if not evidence_row:
            raise RuntimeError("Table 1 evidence is missing")
        evidence_quote = str(evidence_row["quote"] or "")
        for sequence, source_gene in TARGETS.items():
            if sequence not in evidence_quote:
                raise RuntimeError(f"Table 1 evidence does not contain {sequence}")
            row = conn.execute(
                "SELECT candidate_id, payload_json, provisional_class, "
                "classification_evidence_ids FROM candidate_observations "
                "WHERE study_id=? AND data_profile='peptide_observation' "
                "AND candidate_id IN (SELECT candidate_id FROM candidate_observations "
                "WHERE study_id=?)",
                (STUDY_ID, STUDY_ID),
            ).fetchall()
            target = None
            for candidate in row:
                try:
                    payload = json.loads(candidate["payload_json"] or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    payload = {}
                candidate_sequence = "".join(
                    str(payload.get("peptide_sequence") or payload.get("peptide") or "").split()
                ).upper()
                if candidate_sequence == sequence:
                    target = (candidate, payload)
                    break
            if target is None:
                raise RuntimeError(f"Candidate {sequence} is missing")
            candidate, payload = target
            old = str(candidate["provisional_class"] or payload.get("provisional_class") or "")
            flat_quote = re.sub(r"\\s+", " ", evidence_quote).strip()
            start = flat_quote.find(source_gene)
            if start < 0:
                raise RuntimeError(f"Table 1 evidence does not contain {source_gene}")
            end = flat_quote.find(sequence, start)
            if end < 0:
                raise RuntimeError(f"Table 1 evidence does not connect {source_gene} to {sequence}")
            quote = flat_quote[start:end + len(sequence)]
            payload.update({
                "provisional_class": "canonical_protein_derived",
                "classification_status": "pending",
                "classification_basis": "direct",
                "classification_confidence": "high",
                "classification_evidence_ids": [TABLE_EVIDENCE_ID],
                "classification_locator": str(evidence_row["locator"] or "page 30; Table 1"),
                "classification_quote": quote,
                "classification_rationale": (
                    f"Table 1 将 {sequence} 与经典蛋白 {source_gene} 逐行对应，"
                    "没有点突变、移码或非编码区来源标记，因此归入经典蛋白来源。"
                ),
                "classification_version": "v3-evidence-correction",
                "original_origin_text": source_gene,
            })
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?, provisional_class=?, "
                "classification_status=?, classification_basis=?, classification_confidence=?, "
                "classification_evidence_ids=?, classification_locator=?, classification_quote=?, "
                "classification_rationale=?, classification_version=?, original_origin_text=? "
                "WHERE candidate_id=?",
                (
                    json.dumps(payload, ensure_ascii=False),
                    "canonical_protein_derived", "pending", "direct", "high",
                    json.dumps([TABLE_EVIDENCE_ID], ensure_ascii=False),
                    payload["classification_locator"], payload["classification_quote"],
                    payload["classification_rationale"], "v3-evidence-correction", source_gene,
                    candidate["candidate_id"],
                ),
            )
            changed.append({"candidate_id": candidate["candidate_id"], "sequence": sequence, "old": old})
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"study_id": STUDY_ID, "changed": changed}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
