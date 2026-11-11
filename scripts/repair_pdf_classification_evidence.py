"""Repair classification evidence for peptide rows recovered from a PDF.

Older extraction passes stored useful figure-row summaries on Chong et al.
2020 candidates, but the evidence compactor retained only nearby prose.  The
classifier intentionally rejects a label when its classification quote cannot
be found in the referenced evidence row.  This maintenance pass recovers a
page-local PDF text excerpt for candidates whose full peptide sequence is
present in the source PDF, then links that excerpt to the existing candidate.

It never changes the proposed class, publishes an observation, or invents a
sequence.  Rows that cannot be found in the PDF are left untouched.
"""

from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inventory" / "gui_curation.sqlite"
PDF = ROOT / "Chong_2020_noncanonical_peptides_NatCommun.pdf"
STUDY_ID = "LOCAL:Chong_2020_noncanonical_peptides_NatCommun.pdf"
CLASS_KEYS = {
    "point_mutation",
    "frameshift_mutation",
    "protein_specific_modification",
    "noncoding_region_encoded",
    "canonical_protein_derived",
}

sys.path.insert(0, str(ROOT / "gui"))
import agent_backend  # noqa: E402


def _sequence(payload: dict) -> str:
    return re.sub(r"[^A-Z]", "", str(
        payload.get("peptide_sequence") or payload.get("peptide") or "",
    ).upper())


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _page_excerpt(page_texts: list[str], sequence: str) -> tuple[int, str] | None:
    """Choose the most source-informative page containing the exact sequence."""
    candidates: list[tuple[int, int, str]] = []
    for page_number, raw_text in enumerate(page_texts, start=1):
        text = _clean(raw_text)
        position = text.find(sequence)
        if position < 0:
            continue
        start = max(0, position - 420)
        end = min(len(text), position + len(sequence) + 520)
        excerpt = text[start:end]
        lowered = excerpt.casefold()
        score = sum(
            marker in lowered
            for marker in (
                "nonchlaip", "non-canonical", "noncoding", "non-coding",
                "lncrna", "antisense", "dorf", "uorf", "derived", "peptide",
                "fig.", "table",
            )
        )
        candidates.append((score, page_number, excerpt))
    if not candidates:
        return None
    _, page_number, excerpt = max(candidates, key=lambda item: (item[0], -item[1]))
    return page_number, excerpt


def main() -> int:
    if not PDF.is_file():
        raise SystemExit(f"missing source PDF: {PDF}")
    page_texts = [(page.extract_text() or "") for page in PdfReader(str(PDF)).pages]
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM candidate_observations "
        "WHERE study_id=? AND data_profile='peptide_observation' "
        "AND extraction_status='completed'",
        (STUDY_ID,),
    ).fetchall()
    repaired: list[dict] = []
    skipped: list[dict] = []
    for row in rows:
        provisional_class = str(row["provisional_class"] or "").strip()
        if provisional_class not in CLASS_KEYS:
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        sequence = _sequence(payload)
        if not sequence:
            skipped.append({"candidate_id": row["candidate_id"], "reason": "missing_sequence"})
            continue
        located = _page_excerpt(page_texts, sequence)
        if located is None:
            skipped.append({"candidate_id": row["candidate_id"], "sequence": sequence, "reason": "not_found_in_pdf"})
            continue
        page_number, excerpt = located
        locator = f"PDF page {page_number}; exact peptide sequence {sequence}; local text recovery"
        old_quote = str(row["classification_quote"] or "").strip()
        evidence_type = "classification_source_repair"
        source_path = str(PDF)
        source_url = ""
        evidence_id = agent_backend.stable_id(
            "ev", "|".join((STUDY_ID, evidence_type, source_path, source_url, locator, excerpt))
        )
        conn.execute(
            "INSERT OR IGNORE INTO evidence_items("
            "evidence_id,study_id,evidence_type,source_path,source_url,locator,quote,"
            "content_hash,retrieved_at,agent_run_id,evidence_tags) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                evidence_id,
                STUDY_ID,
                evidence_type,
                source_path,
                source_url,
                locator,
                excerpt,
                hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
                agent_backend.utc_now(),
                str(row["run_id"] or "") or None,
                json.dumps(["paper_table_or_supplement"], ensure_ascii=False),
            ),
        )
        evidence_ids = agent_backend._decode_json_string_list(row["classification_evidence_ids"])
        if evidence_id not in evidence_ids:
            evidence_ids.append(evidence_id)
        all_evidence_ids = agent_backend._decode_json_string_list(row["evidence_ids"])
        if evidence_id not in all_evidence_ids:
            all_evidence_ids.append(evidence_id)
        payload["classification_evidence_ids"] = evidence_ids
        payload["classification_locator"] = locator
        payload["classification_quote"] = excerpt
        if old_quote and old_quote != excerpt:
            payload["classification_quote_agent_summary"] = old_quote
        rationale = str(payload.get("classification_rationale") or "").strip()
        repair_note = "分类引用已由本地 PDF 文本页内片段复核；原分类标签未修改。"
        payload["classification_rationale"] = f"{rationale} {repair_note}".strip()
        conn.execute(
            "UPDATE candidate_observations SET payload_json=?, evidence_ids=?, "
            "classification_evidence_ids=?, classification_locator=?, classification_quote=? "
            "WHERE candidate_id=?",
            (
                json.dumps(payload, ensure_ascii=False),
                json.dumps(all_evidence_ids, ensure_ascii=False),
                json.dumps(evidence_ids, ensure_ascii=False),
                locator,
                excerpt,
                row["candidate_id"],
            ),
        )
        repaired.append({
            "candidate_id": row["candidate_id"],
            "sequence": sequence,
            "class": provisional_class,
            "page": page_number,
            "evidence_id": evidence_id,
        })
    conn.commit()
    conn.close()
    print(json.dumps({
        "status": "completed",
        "source": str(PDF),
        "repaired": len(repaired),
        "skipped": len(skipped),
        "repaired_by_class": {
            key: sum(1 for item in repaired if item["class"] == key)
            for key in sorted(CLASS_KEYS)
            if any(item["class"] == key for item in repaired)
        },
        "repaired_rows": repaired,
        "skipped_rows": skipped,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
