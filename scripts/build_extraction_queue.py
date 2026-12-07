"""Build a resumable literature extraction queue from locally cached full texts.

Reads the working curation database, selects literature candidates that are
still pending and have a cached full text in data/raw/literature_cache, scores
them by topic relevance, and writes a CSV queue for the next extraction batch.

The script is read-only with respect to the database and writes only the CSV.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(r"D:\AAA课题\data\inventory\gui_curation.sqlite")
CACHE_DIR = Path(r"D:\AAA课题\data\raw\literature_cache")
OUTPUT_PATH = Path(r"D:\AAA课题\data\inventory\extraction_queue_20261126.csv")
TOP_N = 60

KEYWORD_GROUPS = {
    "mutation_neoantigen": (
        "neoantigen", "tumor antigen", "cancer antigen", "somatic mutation",
        "point mutation", "missense", "mutated", "kras", "npm1", "tp53",
    ),
    "frameshift": ("frameshift", "insertion", "deletion", "indel"),
    "noncoding": (
        "noncoding", "non-coding", "noncanonical orf", "alternative orf",
        "lncrna", "untranslated region", "cryptic peptide",
    ),
    "ptm": (
        "phosphopeptide", "phosphorylated", "phosphorylation", "glycosylation",
        "post-translational", "citrullination", "acetylation", "ptm",
    ),
    "presentation": (
        "immunopeptidomics", "hla", "mhc", "antigen presentation",
        "tcr", "t-cell receptor", "cdr3", "epitope", "binding",
    ),
    "assay": (
        "validation", "functional", "immunogenicity", "elispot", "tetramer",
        "cytotoxicity", "single-cell", "sequencing",
    ),
}

group_bonus = {
    "mutation_neoantigen": 4,
    "frameshift": 3,
    "noncoding": 3,
    "ptm": 3,
    "presentation": 1,
    "assay": 1,
}


def cached_files() -> dict[str, Path]:
    return {
        path.name.lower(): path
        for path in CACHE_DIR.iterdir()
        if path.is_file()
    }


def parse_year(value: str) -> int:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return int(match.group(0)) if match else 0


def score_candidate(row: sqlite3.Row, file_path: Path) -> tuple[int, list[str]]:
    title = str(row["title"] or "")
    doi = str(row["doi"] or "")
    year = parse_year(str(row["year"] or ""))
    source = str(row["source"] or "")
    metadata = str(row["metadata_json"] or "")
    haystack = " ".join((title, doi, metadata)).lower()

    score = 0
    tags: list[str] = []
    for group, keywords in KEYWORD_GROUPS.items():
        hits = [kw for kw in keywords if kw in haystack]
        if hits:
            score += group_bonus[group]
            tags.append(f"{group}:{hits[0]}")

    if year >= 2023:
        score += 2
    elif year >= 2020:
        score += 1

    suffix = file_path.suffix.lower()
    if suffix == ".xml":
        score += 2
    elif suffix == ".pdf":
        score += 1
    elif "abstract" in file_path.name.lower():
        score -= 3

    if "training_seed" in source:
        score += 3
    if doi:
        score += 1

    return score, tags


def main() -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(DB_PATH)
    if not CACHE_DIR.exists():
        raise FileNotFoundError(CACHE_DIR)

    files = cached_files()
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT candidate_id, pmid, doi, title, journal, year, source,
                   fulltext_status, extraction_status, downloaded_path,
                   metadata_json, selected_for_review
            FROM literature_candidates
            WHERE COALESCE(extraction_status,'pending') IN ('pending','failed','paused')
              AND candidate_id NOT IN (
                  SELECT a.candidate_id FROM literature_extraction_attempts a
                  WHERE a.status IN ('completed','no_observation')
                    AND a.rowid = (
                        SELECT MAX(b.rowid) FROM literature_extraction_attempts b
                        WHERE b.candidate_id = a.candidate_id
                    )
              )
            """
        ).fetchall()
        processed_studies = {
            str(item[0]) for item in conn.execute(
                "SELECT DISTINCT study_id FROM candidate_observations "
                "WHERE data_profile='peptide_observation' AND extraction_status='completed' "
                "AND COALESCE(record_status,'active')='active'"
            )
        }
        studies = {}
        for study in conn.execute("SELECT study_id, pmid, doi FROM studies"):
            if study["pmid"]:
                studies[f"PMID:{study['pmid']}"] = study["study_id"]
            if study["doi"]:
                studies[f"DOI:{study['doi']}"] = study["study_id"]
    finally:
        conn.close()

    queue: list[dict[str, object]] = []
    skipped_processed = 0
    for row in rows:
        raw_path = str(row["downloaded_path"] or "")
        if not raw_path:
            continue
        file_path = files.get(os.path.basename(raw_path).lower())
        if file_path is None:
            continue
        score, tags = score_candidate(row, file_path)
        pmid = str(row["pmid"] or "")
        doi = str(row["doi"] or "")
        study_id = studies.get(f"PMID:{pmid}") or studies.get(f"DOI:{doi}") or ""
        if study_id in processed_studies or f"ARCHIVE:{row['candidate_id']}" in processed_studies:
            skipped_processed += 1
            continue
        queue.append(
            {
                "score": score,
                "candidate_id": row["candidate_id"],
                "study_id": study_id,
                "pmid": pmid,
                "doi": doi,
                "title": row["title"],
                "journal": row["journal"],
                "year": row["year"],
                "source": row["source"],
                "local_path": str(file_path),
                "file_type": file_path.suffix.lower(),
                "file_size": file_path.stat().st_size,
                "reason_tags": "|".join(tags),
                "selected_for_review": row["selected_for_review"],
            }
        )

    queue.sort(key=lambda item: (-int(item["score"]), str(item["candidate_id"])))
    selected = queue[:TOP_N]
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "rank", "score", "candidate_id", "study_id", "pmid", "doi",
                "title", "journal", "year", "source", "local_path",
                "file_type", "file_size", "reason_tags", "selected_for_review",
            ],
        )
        writer.writeheader()
        for index, item in enumerate(selected, start=1):
            writer.writerow({"rank": index, **item})

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database": str(DB_PATH),
        "cache_dir": str(CACHE_DIR),
        "pending_with_cached_fulltext": len(queue),
        "skipped_already_processed": skipped_processed,
        "queued": len(selected),
        "output": str(OUTPUT_PATH),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
