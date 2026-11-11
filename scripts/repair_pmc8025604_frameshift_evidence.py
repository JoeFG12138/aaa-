"""Bind the shared fs-epitope paragraph to the exact peptide sequences.

The Agent correctly recovered the three sequences from the Figure 2 paragraph,
but the first source-review pass treated the paper-level fs wording as
insufficient.  This repair is deliberately narrow: it requires the exact
sequence recovery evidence and the paper passage that defines the surrounding
peptides as frameshift-derived.  It never changes rejected observations.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


STUDY_ID = "ARCHIVE:lit_pmc8025604"
TARGETS = {
    "MSYFPILFF": "ev_323e44742d08aa4f",
    "LIWKRVFIL": "ev_30c751b335d4022c",
    "RFFPITPPV": "ev_899fc504c987c020",
}
MECHANISM_EVIDENCE_ID = "ev_2b8a9fd31e89dedc"
MECHANISM_FRAGMENT = "fs-peptides"


def _normalise(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def main() -> int:
    conn = agent_backend.connect()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup = ROOT / "data" / "inventory" / f"gui_curation.before_pmc8025604_frameshift_repair_{stamp}.sqlite"
    shutil.copy2(agent_backend.DB, backup)
    changed: list[dict] = []
    try:
        ids = tuple(TARGETS.values()) + (MECHANISM_EVIDENCE_ID,)
        placeholders = ",".join("?" for _ in ids)
        evidence_rows = conn.execute(
            f"SELECT evidence_id,locator,quote FROM evidence_items "
            f"WHERE study_id=? AND evidence_id IN ({placeholders})",
            (STUDY_ID, *ids),
        ).fetchall()
        evidence = {str(row["evidence_id"]): dict(row) for row in evidence_rows}
        if len(evidence) != len(ids):
            missing = [item for item in ids if item not in evidence]
            raise RuntimeError(f"missing evidence: {missing}")
        mechanism_quote = _normalise(evidence[MECHANISM_EVIDENCE_ID]["quote"])
        if MECHANISM_FRAGMENT not in mechanism_quote or "frameshift" not in mechanism_quote.lower():
            raise RuntimeError("frameshift mechanism passage was not found in the saved evidence")

        rows = conn.execute(
            "SELECT candidate_id,payload_json,provisional_class,review_status "
            "FROM candidate_observations WHERE study_id=? AND data_profile='peptide_observation'",
            (STUDY_ID,),
        ).fetchall()
        for row in rows:
            if str(row["review_status"] or "") == "rejected":
                continue
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            sequence = re.sub(
                r"[^A-Z]", "", str(payload.get("peptide_sequence") or payload.get("peptide") or "").upper()
            )
            if sequence not in TARGETS:
                continue
            sequence_evidence = evidence[TARGETS[sequence]]
            sequence_quote = _normalise(sequence_evidence["quote"])
            if sequence not in sequence_quote:
                raise RuntimeError(f"sequence {sequence} is absent from its saved evidence")
            evidence_ids = [TARGETS[sequence], MECHANISM_EVIDENCE_ID]
            locator = "; ".join(
                dict.fromkeys(
                    _normalise(evidence[item]["locator"])
                    for item in evidence_ids
                    if _normalise(evidence[item]["locator"])
                )
            )
            quote = f"{sequence_quote[:900]} {mechanism_quote[:900]}"
            rationale = (
                "原文在同一结果段先定义 fs-peptides 为由相同 frameshift mutation 产生的肽，"
                f"随后将 {sequence} 列为对应的共享 MHC-I epitope；因此按可定位证据归入 frameshift_mutation。"
            )
            old = str(row["provisional_class"] or payload.get("provisional_class") or "")
            payload.update({
                "provisional_class": "frameshift_mutation",
                "classification_status": "pending",
                "classification_basis": "direct",
                "classification_confidence": "high",
                "classification_evidence_ids": evidence_ids,
                "classification_locator": locator,
                "classification_quote": quote,
                "classification_rationale": rationale,
                "classification_version": "v4-pmc8025604-evidence",
                "source_class_agent_uncertainty": "序列与论文的 frameshift 来源通过同一结果段和精确序列证据绑定。",
            })
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?,provisional_class=?,"
                "classification_status=?,classification_basis=?,classification_confidence=?,"
                "classification_evidence_ids=?,classification_locator=?,classification_quote=?,"
                "classification_rationale=?,classification_version=? WHERE candidate_id=?",
                (
                    json.dumps(payload, ensure_ascii=False),
                    "frameshift_mutation",
                    "pending",
                    "direct",
                    "high",
                    json.dumps(evidence_ids, ensure_ascii=False),
                    locator,
                    quote,
                    rationale,
                    "v4-pmc8025604-evidence",
                    row["candidate_id"],
                ),
            )
            changed.append({"candidate_id": row["candidate_id"], "sequence": sequence, "old": old})
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"status": "applied", "study_id": STUDY_ID, "backup": str(backup), "changed": changed}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
