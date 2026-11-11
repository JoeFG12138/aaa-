"""Register two open-access noncoding-antigen papers for Agent extraction.

The full-text XML files are downloaded separately and are treated as source
evidence.  This script only upserts literature metadata; it never creates
peptide labels or observations.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inventory" / "gui_curation.sqlite"
CACHE = ROOT / "data" / "raw" / "literature_cache"

PAPERS = {
    "lit_07442105722d019e": "lit_07442105722d019e.xml",
    "lit_rnf10_uorf_2023": "lit_rnf10.xml",
}


def local_name(tag: str) -> str:
    return str(tag or "").rsplit("}", 1)[-1].lower()


def text(element: ET.Element | None) -> str:
    return " ".join("".join(element.itertext()).split()) if element is not None else ""


def metadata(root: ET.Element) -> dict[str, str]:
    article_meta = next((e for e in root.iter() if local_name(e.tag) == "article-meta"), None)
    journal_meta = next((e for e in root.iter() if local_name(e.tag) == "journal-meta"), None)
    if article_meta is None:
        raise ValueError("article-meta is missing")
    ids = {
        str(e.attrib.get("pub-id-type") or "").lower(): text(e)
        for e in article_meta.iter()
        if local_name(e.tag) == "article-id"
    }
    title = text(next((e for e in article_meta.iter() if local_name(e.tag) == "article-title"), None))
    journal = text(next((e for e in (journal_meta.iter() if journal_meta is not None else []) if local_name(e.tag) == "journal-title"), None))
    year = text(next((e for e in article_meta.iter() if local_name(e.tag) == "year"), None))
    authors = []
    for name in (e for e in article_meta.iter() if local_name(e.tag) == "name"):
        surname = text(next((e for e in name if local_name(e.tag) == "surname"), None))
        given = text(next((e for e in name if local_name(e.tag) == "given-names"), None))
        if surname:
            authors.append(" ".join(part for part in (surname, given) if part))
    return {
        "pmcid": ids.get("pmcid", ""),
        "pmid": ids.get("pmid", ""),
        "doi": ids.get("doi", ""),
        "title": title,
        "journal": journal,
        "year": year,
        "authors": ", ".join(authors),
    }


def main() -> int:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    result = []
    for candidate_id, filename in PAPERS.items():
        path = CACHE / filename
        if not path.is_file():
            raise SystemExit(f"missing full text: {path}")
        meta = metadata(ET.parse(path).getroot())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        payload = {
            "candidate_id": candidate_id,
            "source": "open_access_training_seed",
            **meta,
            "external_id": meta["pmcid"] or meta["pmid"] or candidate_id,
            "downloaded_path": str(path),
            "downloaded_bytes": path.stat().st_size,
            "downloaded_sha256": digest,
            "open_access": True,
        }
        existing = conn.execute(
            "SELECT candidate_id FROM literature_candidates WHERE candidate_id=?", (candidate_id,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE literature_candidates SET title=?,journal=?,year=?,pmid=?,doi=?,authors=?,metadata_json=?,"
                "download_status='downloaded',fulltext_status='downloaded',downloaded_path=?,downloaded_sha256=?,"
                "downloaded_bytes=?,downloaded_at=?,last_seen_at=? WHERE candidate_id=?",
                (
                    meta["title"], meta["journal"], meta["year"], meta["pmid"], meta["doi"], meta["authors"],
                    json.dumps(payload, ensure_ascii=False), str(path), digest, path.stat().st_size, now, now, candidate_id,
                ),
            )
            action = "updated"
        else:
            conn.execute(
                "INSERT INTO literature_candidates(candidate_id,search_id,source,external_id,pmid,doi,title,journal,year,authors,"
                "abstract_url,fulltext_url,open_access,metadata_json,first_seen_at,last_seen_at,status,fulltext_status,"
                "extraction_status,label_status,download_status,downloaded_path,downloaded_sha256,downloaded_bytes,downloaded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    candidate_id, "classifier_training_seed_20261107", "open_access_training_seed", payload["external_id"],
                    meta["pmid"], meta["doi"], meta["title"], meta["journal"], meta["year"], meta["authors"],
                    f"https://pubmed.ncbi.nlm.nih.gov/{meta['pmid']}/" if meta["pmid"] else "",
                    f"https://www.ncbi.nlm.nih.gov/pmc/articles/{meta['pmcid']}/" if meta["pmcid"] else "",
                    1, json.dumps(payload, ensure_ascii=False), now, now, "discovered", "downloaded", "pending", "pending",
                    "downloaded", str(path), digest, path.stat().st_size, now,
                ),
            )
            action = "inserted"
        result.append({"candidate_id": candidate_id, "action": action, **meta})
    conn.commit()
    conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
