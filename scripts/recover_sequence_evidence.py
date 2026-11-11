"""Recover compact, source-located peptide sequence evidence for Agent runs.

The normal evidence builder stores long document blocks.  A peptide sequence
can therefore be present in the local evidence database while being omitted
from the compact model context.  This script adds small evidence records around
explicit amino-acid sequences and around the paper's origin statements.  It
never assigns a class and never creates candidate observations.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend  # noqa: E402
from run_agent_training_batch_v2 import _candidate_rows, _resolve_cached_path  # noqa: E402


CLASS_MARKERS = re.compile(
    r"frameshift|frame[- ]?shift|indel|missense|point mutation|single[- ]nucleotide|"
    r"non[- ]coding|noncoding|lncRNA|alternative ORF|altORF|cryptic ORF|"
    r"phospho|glycosyl|citrull|acetyl|post[- ]translational|canonical protein|"
    r"wild[- ]type protein|neoantigen|noncanonical",
    re.IGNORECASE,
)
PEPTIDE_MARKERS = re.compile(
    r"peptide|epitope|antigen|ligand|neoantigen|pMHC|MHC|HLA|sequence",
    re.IGNORECASE,
)
SEQUENCE = re.compile(r"(?<![A-Za-z])[ACDEFGHIKLMNPQRSTVWY]{8,30}(?![A-Za-z])")
# PDF text extraction often inserts a space inside a peptide row, for example
# ``HMTEVVR HC``.  Normalize the captured residue run before storing it.
SPACED_SEQUENCE = re.compile(
    r"(?<![A-Za-z0-9])([ACDEFGHIKLMNPQRSTVWY](?:\s*[ACDEFGHIKLMNPQRSTVWY]){7,29})(?![A-Za-z0-9])"
)
NON_PEPTIDE_CONTEXT = re.compile(
    r"\b(?:CDR3|TCR(?:alpha|beta|α|β)?|TRAV\d|TRBV\d|TRBJ\d|"
    r"primer|amplicon|plasmid|guide RNA|gRNA)\b",
    re.IGNORECASE,
)
DIRECT_PEPTIDE_CONTEXT = re.compile(
    r"\b(?:peptide|epitope|antigen|ligand|neoantigen|neoepitope|pMHC|"
    r"wild[- ]type|mutant)\b",
    re.IGNORECASE,
)
STOPWORDS = {
    "ABSTRACT", "INTRODUCTION", "MATERIALS", "METHODS", "RESULTS", "DISCUSSION",
    "CONCLUSION", "REFERENCES", "SUPPLEMENTARY", "RESEARCH", "EXPERIMENT",
    "EXPERIMENTAL", "FIGURE", "TABLE", "PROTEIN", "PEPTIDE", "ANTIGEN",
    "IMMUNOGENIC", "COMMUNICATIONS", "STATISTICS", "ANALYSIS", "AVAILABLE",
    "CARRIED", "CARRYING", "CONSTRUCT", "CONSTRUCTS", "DETECTED", "DETERMINE",
    "DETERMINED", "EXPRESSION", "EXPRESSED", "FRAGMENT", "FRAGMENTS", "FUNCTION",
    "FUNCTIONAL", "GENES", "GENOME", "GENOMIC", "INCLUDED", "INVASIVE", "PREDICTED",
    "PREDICTS", "RESEARCH", "SPLICING", "STRATEGY", "SYNTHETIC", "TARGETING",
    "TRANSCRIPT", "TRANSCRIPTS", "TRANSFER", "TYPICALLY", "VALIDATED", "VERIFIED",
    "WHEREAS", "WITHIN", "MATERIAL", "STATEMENT", "COPYRIGHT", "AUTHOR",
}


def _clean_text(raw: str) -> str:
    text = html.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("\u00a0", " ").replace("\u2009", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _read_source(path: Path) -> list[tuple[str, str]]:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        pages: list[tuple[str, str]] = []
        for number, page in enumerate(PdfReader(str(path), strict=False).pages, start=1):
            text = _clean_text(page.extract_text() or "")
            if text:
                pages.append((f"PDF page {number}", text))
        return pages
    return [("full text", _clean_text(path.read_text(encoding="utf-8", errors="ignore")))]


def _sequence_score(text: str, start: int, end: int) -> int:
    left = max(0, start - 500)
    right = min(len(text), end + 500)
    local = text[left:right]
    return (
        6 * len(PEPTIDE_MARKERS.findall(local))
        + 8 * len(CLASS_MARKERS.findall(local))
        + (4 if "table" in local.lower() or "supplement" in local.lower() else 0)
    )


def _excerpt(text: str, start: int, end: int, width: int = 900) -> str:
    left = max(0, start - 360)
    right = min(len(text), max(end + 480, left + width))
    return text[left:right].strip()[:1400]


def _origin_excerpt(text: str, marker: re.Match[str]) -> str:
    left = max(0, marker.start() - 520)
    right = min(len(text), marker.end() + 700)
    return text[left:right].strip()[:1400]


def _ensure_study(metadata: dict) -> str:
    candidate_id = str(metadata.get("candidate_id") or "")
    study_id = f"ARCHIVE:{candidate_id}"
    conn = agent_backend.connect()
    try:
        conn.execute(
            "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(study_id) DO UPDATE SET "
            "pmid=excluded.pmid,doi=excluded.doi,title=excluded.title,journal=excluded.journal,"
            "year=excluded.year,source_url=excluded.source_url,updated_at=excluded.updated_at",
            (
                study_id, str(metadata.get("pmid") or ""), str(metadata.get("doi") or ""),
                str(metadata.get("title") or candidate_id), str(metadata.get("journal") or ""),
                str(metadata.get("year") or ""), f"archive://{candidate_id}", "metadata",
                agent_backend.utc_now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return study_id


def recover(candidate_id: str, max_sequences: int = 24) -> dict:
    rows = _candidate_rows([candidate_id])
    if not rows:
        return {"candidate_id": candidate_id, "status": "missing_metadata"}
    metadata = rows[0]
    path = _resolve_cached_path(metadata)
    if path is None:
        return {"candidate_id": candidate_id, "status": "missing_file"}
    study_id = _ensure_study(metadata)
    pages = _read_source(path)
    candidates: dict[str, tuple[int, str, str]] = {}
    origin: tuple[int, str, str] | None = None
    for locator, page_text in pages:
        for match in CLASS_MARKERS.finditer(page_text):
            score = len(CLASS_MARKERS.findall(page_text[max(0, match.start() - 700):match.end() + 700]))
            excerpt = _origin_excerpt(page_text, match)
            if origin is None or score > origin[0]:
                origin = (score, locator, excerpt)
        sequence_matches = list(SEQUENCE.finditer(page_text))
        sequence_matches.extend(SPACED_SEQUENCE.finditer(page_text))
        for match in sequence_matches:
            sequence = re.sub(r"\s+", "", match.group(1) if match.lastindex else match.group(0)).upper()
            if sequence in STOPWORDS or len(sequence) < 8:
                continue
            local = page_text[max(0, match.start() - 260):match.end() + 300]
            if NON_PEPTIDE_CONTEXT.search(local):
                continue
            if not DIRECT_PEPTIDE_CONTEXT.search(local):
                continue
            if not PEPTIDE_MARKERS.search(local) and not CLASS_MARKERS.search(local):
                continue
            score = _sequence_score(page_text, match.start(), match.end())
            excerpt = _excerpt(page_text, match.start(), match.end())
            current = candidates.get(sequence)
            if current is None or score > current[0]:
                candidates[sequence] = (score, locator, excerpt)
    ranked = sorted(candidates.items(), key=lambda item: (-item[1][0], item[0]))[: max(1, int(max_sequences))]
    saved: list[dict] = []
    for sequence, (score, locator, excerpt) in ranked:
        evidence_locator = f"{locator}; peptide sequence recovery; exact sequence {sequence}"
        evidence_id = agent_backend.save_evidence(
            study_id, "sequence_recovery", str(path), "", evidence_locator, excerpt,
            evidence_tags=["paper_table_or_supplement"],
        )
        saved.append({"sequence": sequence, "score": score, "evidence_id": evidence_id, "locator": evidence_locator})
    if origin is not None:
        _score, locator, excerpt = origin
        evidence_locator = f"{locator}; peptide origin context recovery"
        evidence_id = agent_backend.save_evidence(
            study_id, "origin_recovery", str(path), "", evidence_locator, excerpt,
            evidence_tags=["paper_table_or_supplement"],
        )
    return {
        "candidate_id": candidate_id, "study_id": study_id, "status": "completed",
        "source": str(path), "sequence_evidence": len(saved), "sequences": saved,
        "origin_evidence": bool(origin),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate_ids", nargs="+")
    parser.add_argument("--max-sequences", type=int, default=24)
    args = parser.parse_args()
    results = [recover(value, args.max_sequences) for value in args.candidate_ids]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
