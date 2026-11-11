"""Repair stored classification quotes that are present in their evidence.

The origin classifier requires a candidate's classification quote to be
locatable inside one of its stored evidence items.  Some older Agent runs
saved a broad summary quote while the evidence row contains the exact table
or paragraph text.  This script replaces only that summary quote with a
short, sequence-centred excerpt from the already stored evidence.  It never
changes a class, sequence, evidence id, paper, or publication state.

Run without ``--apply`` to inspect repairs.  Use ``--apply`` after reviewing
the JSON report to update the writable curation database.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inventory" / "gui_curation.sqlite"
CLASS_KEYS = {
    "point_mutation",
    "frameshift_mutation",
    "protein_specific_modification",
    "noncoding_region_encoded",
    "canonical_protein_derived",
}
MAX_SEQUENCE_CENTRED_QUOTE = 700

import sys
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend  # noqa: E402


def _json(value: object, default: object) -> object:
    try:
        return json.loads(value or json.dumps(default, ensure_ascii=False))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _sequence(payload: dict) -> str:
    value = str(payload.get("peptide_sequence") or payload.get("peptide") or "")
    return re.sub(r"[^A-Z]", "", value.upper())


def _normalise(value: object) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\u00ad", "")
    text = re.sub(r"\s+", " ", text).strip().casefold()
    text = re.sub(r"\s+([\(\)\[\]\{\},;:/])", r"\1", text)
    text = re.sub(r"([\(\[\{])\s+", r"\1", text)
    text = re.sub(r"\s+([\)\]\}])", r"\1", text)
    text = re.sub(r"\s*-\s*", "-", text)
    return text


def _sequence_match(text: str, sequence: str) -> tuple[int, int] | None:
    """Find a peptide allowing PDF-inserted whitespace between residues."""
    if not text or not sequence:
        return None
    pattern = r"(?<![A-Za-z])" + r"\s*".join(re.escape(ch) for ch in sequence) + r"(?![A-Za-z])"
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if match:
        return match.span()

    # A few extracted tables contain punctuation between every residue.  Use
    # a compact fallback only when the exact residue sequence occurs in the
    # evidence text; the surrounding excerpt remains source text verbatim.
    compact_chars: list[str] = []
    original_positions: list[int] = []
    for index, char in enumerate(text.upper()):
        if "A" <= char <= "Z":
            compact_chars.append(char)
            original_positions.append(index)
    compact = "".join(compact_chars)
    offset = compact.find(sequence)
    if offset < 0:
        return None
    start = original_positions[offset]
    end = original_positions[offset + len(sequence) - 1] + 1
    return start, end


def _excerpt(text: str, span: tuple[int, int]) -> str:
    start, end = span
    left = max(0, start - 220)
    right = min(len(text), end + 420)
    result = re.sub(r"\s+", " ", text[left:right]).strip()
    return result[:1200]


def _repair_rows(conn: sqlite3.Connection, apply: bool) -> tuple[list[dict], list[dict]]:
    rows = conn.execute(
        "SELECT * FROM candidate_observations "
        "WHERE data_profile='peptide_observation' "
        "AND provisional_class IN (?,?,?,?,?) "
        "AND review_status<>'rejected'",
        tuple(sorted(CLASS_KEYS)),
    ).fetchall()
    repairs: list[dict] = []
    skipped: list[dict] = []
    for row in rows:
        payload = _json(row["payload_json"], {})
        if not isinstance(payload, dict):
            payload = {}
        sequence = _sequence(payload)
        evidence_ids = agent_backend._decode_json_string_list(row["classification_evidence_ids"])
        if not evidence_ids:
            evidence_ids = agent_backend._decode_json_string_list(payload.get("classification_evidence_ids"))
        old_quote = str(row["classification_quote"] or payload.get("classification_quote") or "").strip()
        evidence_rows = agent_backend._peptide_origin_evidence(conn, str(row["study_id"] or ""), evidence_ids)
        quote_supported = bool(old_quote) and any(
            _normalise(old_quote) in _normalise(item.get("quote"))
            for item in evidence_rows if item.get("quote")
        )
        # A supported quote can still be too broad. Re-centre every long
        # quote on the current sequence so paper-level terms cannot leak into
        # a different peptide's source label.
        if quote_supported and len(old_quote) <= MAX_SEQUENCE_CENTRED_QUOTE:
            continue
        if not sequence:
            skipped.append({"candidate_id": row["candidate_id"], "reason": "missing_sequence"})
            continue
        match = None
        matched_evidence = None
        for evidence in evidence_rows:
            quote = str(evidence.get("quote") or "")
            span = _sequence_match(quote, sequence)
            if span:
                match = span
                matched_evidence = evidence
                break
        if not match or not matched_evidence:
            skipped.append({
                "candidate_id": row["candidate_id"],
                "sequence": sequence,
                "reason": "sequence_not_found_in_classification_evidence",
            })
            continue
        evidence_quote = str(matched_evidence.get("quote") or "")
        repaired_quote = _excerpt(evidence_quote, match)
        locator = str(row["classification_locator"] or payload.get("classification_locator") or matched_evidence.get("locator") or "").strip()
        if not repaired_quote or not locator:
            skipped.append({"candidate_id": row["candidate_id"], "sequence": sequence, "reason": "empty_repair"})
            continue
        item = {
            "candidate_id": str(row["candidate_id"]),
            "study_id": str(row["study_id"] or ""),
            "sequence": sequence,
            "class": str(row["provisional_class"] or ""),
            "evidence_id": str(matched_evidence.get("evidence_id") or ""),
            "locator": locator,
            "old_quote": old_quote,
            "new_quote": repaired_quote,
        }
        repairs.append(item)
        if not apply:
            continue
        payload["classification_evidence_ids"] = evidence_ids
        payload["classification_locator"] = locator
        payload["classification_quote"] = repaired_quote
        if old_quote and old_quote != repaired_quote:
            payload["classification_quote_agent_summary"] = old_quote
        payload["classification_rationale"] = (
            f"{str(payload.get('classification_rationale') or '').strip()} "
            "分类引用已从同一候选的已保存原文证据中按肽序列定位恢复。"
        ).strip()
        conn.execute(
            "UPDATE candidate_observations SET payload_json=?, "
            "classification_locator=?, classification_quote=?, "
            "classification_evidence_ids=? WHERE candidate_id=?",
            (
                json.dumps(payload, ensure_ascii=False),
                locator,
                repaired_quote,
                json.dumps(evidence_ids, ensure_ascii=False),
                str(row["candidate_id"]),
            ),
        )
    return repairs, skipped


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write repaired quotes to the curation database")
    args = parser.parse_args()
    if not DB.is_file():
        raise SystemExit(f"missing database: {DB}")
    backup = ""
    if args.apply:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = DB.with_name(f"{DB.name}.before_training_evidence_repair_{stamp}.bak")
        shutil.copy2(DB, backup_path)
        backup = str(backup_path)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    repairs, skipped = _repair_rows(conn, args.apply)
    if args.apply:
        conn.commit()
    conn.close()
    print(json.dumps({
        "status": "applied" if args.apply else "dry_run",
        "database": str(DB),
        "backup": backup,
        "repair_count": len(repairs),
        "skipped_count": len(skipped),
        "repairs": repairs,
        "skipped": skipped,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
