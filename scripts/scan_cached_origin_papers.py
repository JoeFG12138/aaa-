"""Scan archived literature PDFs for candidate source-class papers."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from pypdf import PdfReader


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "build" / "TCR_pMHC_Workbench_extraction_view-preserved-runtime"
CACHE = ARCHIVE / "literature_cache"
DATABASE = ARCHIVE / "gui_curation.sqlite"

MARKERS = {
    "point_mutation": re.compile(
        r"point mutation|single[- ]nucleotide (?:variant|mutation)|\bSNV\b|"
        r"missense mutation|amino[- ]acid substitution|mutant KRAS|neoepitope",
        re.IGNORECASE,
    ),
    "frameshift_mutation": re.compile(
        r"frameshift|frame[- ]shift|microsatellite instability|\bMSI[- ]H?\b|"
        r"indel[- ]derived",
        re.IGNORECASE,
    ),
    "protein_specific_modification": re.compile(
        r"phosphopeptide|phosphorylated peptide|phosphorylation|glycosylated peptide|"
        r"citrullinated peptide|post[- ]translational modification",
        re.IGNORECASE,
    ),
    "noncoding_region_encoded": re.compile(
        r"non[- ]canonical|non[- ]coding|noncoding|cryptic (?:ORF|open reading frame|peptide)|"
        r"alternative (?:ORF|open reading frame|translation)|ncORF|altORF|lncRNA",
        re.IGNORECASE,
    ),
    "canonical_protein_derived": re.compile(
        r"canonical (?:protein|ORF|open reading frame)|wild[- ]type protein[- ]coding|"
        r"canonical tumor[- ]associated antigen|tumor[- ]associated antigen",
        re.IGNORECASE,
    ),
}
PEPTIDE_PATTERN = re.compile(r"(?<![A-Za-z])[ACDEFGHIKLMNPQRSTVWY]{8,30}(?![A-Za-z])")
SUPPLEMENT_PATTERN = re.compile(r"supplement|figure\s+s\d|table\s+s\d", re.IGNORECASE)


def main() -> int:
    conn = sqlite3.connect(f"file:{DATABASE.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT candidate_id,pmid,title,journal,year FROM literature_candidates "
        "WHERE downloaded_path IS NOT NULL AND fulltext_status='downloaded'"
    ).fetchall()
    conn.close()

    results = []
    for row in rows:
        path = CACHE / f"{row['candidate_id']}.pdf"
        if not path.is_file():
            continue
        try:
            reader = PdfReader(str(path), strict=False)
            page_texts = [page.extract_text() or "" for page in reader.pages]
        except Exception as exc:
            results.append({"id": row["candidate_id"], "error": str(exc)[:200]})
            continue
        text = "\n".join(page_texts)
        counts = {key: len(pattern.findall(text)) for key, pattern in MARKERS.items()}
        sequence_count = len(set(PEPTIDE_PATTERN.findall(text)))
        if not any(counts.values()) or not sequence_count:
            continue
        snippets = {}
        for key, pattern in MARKERS.items():
            match = pattern.search(text)
            if not match:
                continue
            start = max(0, match.start() - 220)
            end = min(len(text), match.end() + 340)
            snippets[key] = re.sub(r"\s+", " ", text[start:end]).strip()
        results.append({
            "candidate_id": row["candidate_id"],
            "pmid": row["pmid"],
            "title": row["title"],
            "journal": row["journal"],
            "year": row["year"],
            "page_count": len(page_texts),
            "unique_sequence_strings": sequence_count,
            "supplement_only_title": bool(SUPPLEMENT_PATTERN.search(row["title"] or "")),
            "marker_counts": counts,
            "snippets": snippets,
        })
    results.sort(
        key=lambda item: (
            bool(item.get("supplement_only_title")),
            -sum(item.get("marker_counts", {}).values()),
            -item.get("unique_sequence_strings", 0),
        )
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
