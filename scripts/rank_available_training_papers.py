"""Rank cached papers that are plausible peptide-origin training sources.

This is a selection aid only. It never assigns a class or changes the curation
database; final labels still require the Agent's evidence-backed extraction.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_agent_training_batch_v2 as batch

SEQ = re.compile(r"(?<![A-Za-z])[ACDEFGHIKLMNPQRSTVWY]{8,30}(?![A-Za-z])")
MARKERS = {
    "point_mutation": re.compile(r"point mutation|missense|SNV|mutant KRAS|amino.?acid substitution", re.I),
    "frameshift_mutation": re.compile(r"frameshift|frame.?shift|MSI.?H|indel.?derived", re.I),
    "protein_specific_modification": re.compile(r"phospho|citrullin|glycosylat|post.?translational|tryptophan depletion|amino.?acid substitution", re.I),
    "noncoding_region_encoded": re.compile(r"non.?canonical|non.?coding|lncRNA|dORF|altORF|cryptic ORF|alternative ORF|transposable element", re.I),
    "canonical_protein_derived": re.compile(r"canonical protein|wild.?type protein|tumor.?associated antigen|source protein", re.I),
}


def _text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            return "\n".join(page.extract_text() or "" for page in PdfReader(str(path), strict=False).pages)
        except Exception:
            return ""
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    return re.sub(r"<[^>]+>", " ", raw)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    db_path = ROOT / "data" / "inventory" / "gui_curation.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = [dict(row) for row in conn.execute(
        "SELECT candidate_id,pmid,doi,title,journal,year,downloaded_path,downloaded_sha256,downloaded_bytes "
        "FROM literature_candidates WHERE downloaded_path IS NOT NULL"
    ).fetchall()]
    conn.close()
    results = []
    for row in rows:
        path = batch._resolve_cached_path(row)
        if path is None:
            continue
        text = _text(path)
        if not text:
            continue
        marker_counts = {key: len(pattern.findall(text)) for key, pattern in MARKERS.items()}
        sequences = set(SEQ.findall(text))
        score = sum(min(count, 8) for count in marker_counts.values()) + min(len(sequences), 20)
        if score < 3:
            continue
        results.append({
            "candidate_id": row["candidate_id"], "pmid": row["pmid"],
            "title": row["title"], "journal": row["journal"], "year": row["year"],
            "path": str(path), "score": score, "sequence_count": len(sequences),
            "marker_counts": marker_counts,
        })
    results.sort(key=lambda item: (-item["score"], -item["sequence_count"], str(item.get("title") or "")))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
