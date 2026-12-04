"""Deterministic pre-extraction preview for queued tumor-antigen papers.

This script does not call any model. It reads cached XML/HTML/PDF/TXT files,
finds candidate peptide-like strings, HLA alleles and origin keywords, and
writes a locator/quote preview. Results are candidates only and must not be
published or treated as evidence-backed observations.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterable

QUEUE_PATH = Path(r"D:\AAA课题\data\inventory\extraction_queue_20261126.csv")
OUTPUT_PATH = Path(r"D:\AAA课题\data\inventory\preextraction_preview_20261126.csv")
MAX_PAPERS = 12
MAX_PER_TYPE = 8

AA_CLASS = r"[ACDEFGHIKLMNPQRSTVWY]"
PEPTIDE_RE = re.compile(rf"\b{AA_CLASS}{{8,15}}\b")
HLA_RE = re.compile(r"\b(?:HLA-[A-Z]\d{0,2}:?\d{2}:?\d{0,2}|H2-[A-Z][a-z]?\d?)\b", re.I)
STOPWORDS = {
    "RESEARCH", "PRACTICE", "POLICY", "SPECIFIC", "REFERENCES", "REFERENCE",
    "METHOD", "METHODS", "RESULT", "RESULTS", "CONCLUSION", "CONCLUSIONS",
    "ABSTRACT", "INTRODUCTION", "BACKGROUND", "KEYWORDS", "FIGURE", "TABLE",
    "SUPPLEMENTARY", "JOURNAL", "ARTICLE", "LETTER", "EDITORIAL", "REVIEW",
    "CASE", "REPORT", "STUDY", "DESIGN", "SEQUENCE", "PROTEIN", "ANTIGEN",
}

KEYWORDS = {
    "frameshift": re.compile(r"frameshift|frame[- ]shift|insertion|deletion|indel", re.I),
    "point_mutation": re.compile(r"point mutation|missense|somatic mutation|hotspot", re.I),
    "noncoding": re.compile(r"noncoding|non-coding|noncanonical ORF|alternative ORF|lncRNA|cryptic peptide", re.I),
    "ptm": re.compile(r"phosphopeptide|phosphorylated|phosphorylation|glycosylation|post-translational|citrullination", re.I),
}


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".xml", ".html", ".htm"}:
        from bs4 import BeautifulSoup

        raw = path.read_text(encoding="utf-8", errors="replace")
        features = "xml" if suffix == ".xml" else "html.parser"
        return BeautifulSoup(raw, features).get_text("\n")
    if suffix == ".pdf":
        import fitz

        doc = fitz.open(str(path))
        parts = [page.get_text("text") for page in doc]
        doc.close()
        return "\n".join(parts)
    return path.read_text(encoding="utf-8", errors="replace")


def line_and_offset(text: str, start: int) -> tuple[int, int]:
    line = text.count("\n", 0, start) + 1
    last_newline = text.rfind("\n", 0, start)
    return line, start - last_newline - 1


def snippet(text: str, start: int, end: int, radius: int = 110) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    return re.sub(r"\s+", " ", text[left:right]).strip()


def hits_for_regex(text: str, pattern: re.Pattern[str], limit: int) -> Iterable[tuple[str, int, int]]:
    seen: set[str] = set()
    count = 0
    for match in pattern.finditer(text):
        value = re.sub(r"\s+", " ", match.group(0)).strip()
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        yield value, match.start(), match.end()
        count += 1
        if count >= limit:
            break


def main() -> None:
    rows = list(csv.DictReader(QUEUE_PATH.open(encoding="utf-8-sig", newline="")))
    selected = rows[:MAX_PAPERS]
    output: list[dict[str, object]] = []

    for row in selected:
        path = Path(row["local_path"])
        if not path.exists():
            continue
        text = read_text(path)
        paper = {
            "rank": row["rank"],
            "candidate_id": row["candidate_id"],
            "study_id": row["study_id"],
            "title": row["title"],
            "file_type": row["file_type"],
        }

        for value, start, end in hits_for_regex(text, PEPTIDE_RE, MAX_PER_TYPE):
            if value.upper() in STOPWORDS:
                continue
            line, col = line_and_offset(text, start)
            output.append({
                **paper,
                "entity_type": "peptide_like_sequence",
                "value": value,
                "locator": f"line {line}, col {col}, chars {start}-{end}",
                "quote": snippet(text, start, end),
                "hint": "sequence_only_weak",
            })

        for value, start, end in hits_for_regex(text, HLA_RE, MAX_PER_TYPE):
            line, col = line_and_offset(text, start)
            output.append({
                **paper,
                "entity_type": "hla_allele",
                "value": value,
                "locator": f"line {line}, col {col}, chars {start}-{end}",
                "quote": snippet(text, start, end),
                "hint": "allele_context_weak",
            })

        for label, pattern in KEYWORDS.items():
            for value, start, end in hits_for_regex(text, pattern, 4):
                line, col = line_and_offset(text, start)
                output.append({
                    **paper,
                    "entity_type": "origin_keyword",
                    "value": f"{label}: {value}",
                    "locator": f"line {line}, col {col}, chars {start}-{end}",
                    "quote": snippet(text, start, end),
                    "hint": "keyword_context_weak",
                })

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "rank", "candidate_id", "study_id", "title", "file_type",
        "entity_type", "value", "locator", "quote", "hint",
    ]
    with OUTPUT_PATH.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(output)

    print(f"papers={len(selected)} preview_rows={len(output)} output={OUTPUT_PATH}")


if __name__ == "__main__":
    main()
