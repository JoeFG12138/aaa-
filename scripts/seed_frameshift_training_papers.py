"""Register downloaded BioC XML papers as resumable training candidates.

The files are already present in ``data/raw/literature_cache``.  This script
only adds missing literature metadata rows and never creates peptide labels.
Labels still require the Agent extraction and source-label review passes.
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
    "PMC12119627.xml": {"candidate_id": "lit_pmc12119627", "journal": "Frontiers in Immunology"},
    "PMC7393139.xml": {"candidate_id": "lit_pmc7393139", "journal": "Nature Communications"},
    "PMC8025604.xml": {"candidate_id": "lit_pmc8025604", "journal": "Cell"},
    "PMC10184299.xml": {"candidate_id": "lit_pmc10184299", "journal": "Gastroenterology"},
    "PMC12207075.xml": {"candidate_id": "lit_pmc12207075", "journal": "The Journal of Immunology"},
    "PMC12875866.xml": {"candidate_id": "lit_pmc12875866", "journal": "Leukemia"},
    "PMC12119644.xml": {"candidate_id": "lit_pmc12119644", "journal": "Frontiers in Immunology"},
    "PMC5414866.xml": {"candidate_id": "lit_pmc5414866", "journal": "OncoImmunology"},
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def first_document_passage(root: ET.Element) -> tuple[dict[str, str], str]:
    document = root.find("document")
    if document is None:
        # Europe PMC's fullTextXML endpoint returns JATS rather than BioC.
        # Normalize the small metadata subset needed by the literature table
        # into the same infon-style mapping used for BioC files.
        def local_name(tag: str) -> str:
            return str(tag or "").rsplit("}", 1)[-1].lower()

        article_meta = next((item for item in root.iter() if local_name(item.tag) == "article-meta"), None)
        if article_meta is None:
            raise ValueError("XML article metadata is missing")
        infons: dict[str, str] = {}
        for item in article_meta.iter():
            if local_name(item.tag) == "article-id":
                kind = str(item.attrib.get("pub-id-type") or "").strip().lower()
                if kind:
                    infons[f"article-id_{kind}"] = "".join(item.itertext()).strip()
        title_element = next((item for item in article_meta.iter() if local_name(item.tag) == "article-title"), None)
        title = " ".join("".join(title_element.itertext()).split()) if title_element is not None else ""
        year_element = next((item for item in article_meta.iter() if local_name(item.tag) == "year"), None)
        if year_element is not None:
            infons["year"] = "".join(year_element.itertext()).strip()
        journal_meta = next((item for item in root.iter() if local_name(item.tag) == "journal-meta"), None)
        if journal_meta is not None:
            journal_element = next((item for item in journal_meta.iter() if local_name(item.tag) == "journal-title"), None)
            if journal_element is not None:
                infons["journal"] = " ".join("".join(journal_element.itertext()).split())
        for index, name in enumerate(item for item in article_meta.iter() if local_name(item.tag) == "name"):
            surname = next((child for child in name if local_name(child.tag) == "surname"), None)
            given = next((child for child in name if local_name(child.tag) == "given-names"), None)
            if surname is not None:
                infons[f"name_{index}"] = (
                    f"surname:{''.join(surname.itertext()).strip()};"
                    f"given-names:{''.join(given.itertext()).strip() if given is not None else ''}"
                )
        return infons, title
    passage = document.find("passage")
    if passage is None:
        raise ValueError("BioC title passage is missing")
    infons = {item.attrib.get("key", ""): item.text or "" for item in passage.findall("infon")}
    return infons, (passage.findtext("text") or "").strip()


def authors(infons: dict[str, str]) -> str:
    values = []
    for key in sorted(infons):
        if not key.startswith("name_"):
            continue
        value = infons[key]
        fields = dict(part.split(":", 1) for part in value.split(";", 1) if ":" in part)
        surname = fields.get("surname", "").strip()
        given = fields.get("given-names", "").strip()
        if surname:
            values.append(f"{surname} {given}".strip())
    return ", ".join(values)


def main() -> int:
    now = utc_now()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    inserted = []
    for filename, extra in PAPERS.items():
        path = CACHE / filename
        if not path.is_file():
            raise SystemExit(f"Missing cached paper: {path}")
        root = ET.parse(path).getroot()
        infons, title = first_document_passage(root)
        pmcid = infons.get("article-id_pmc") or infons.get("article-id_pmcid") or path.stem
        pmid = infons.get("article-id_pmid", "")
        doi = infons.get("article-id_doi", "")
        year = infons.get("year", "")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        metadata = {
            "candidate_id": extra["candidate_id"],
            "source": "pmc_bioc_seed",
            "external_id": pmcid,
            "pmcid": pmcid,
            "pmid": pmid,
            "doi": doi,
            "title": title,
            "journal": extra["journal"],
            "year": year,
            "authors": authors(infons),
            "downloaded_path": str(path),
            "downloaded_bytes": path.stat().st_size,
            "downloaded_sha256": digest,
            "open_access": True,
        }
        row = conn.execute(
            "SELECT candidate_id FROM literature_candidates WHERE candidate_id=?",
            (extra["candidate_id"],),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE literature_candidates SET title=?,journal=?,year=?,pmid=?,doi=?,authors=?,"
                "metadata_json=?,download_status='downloaded',fulltext_status='downloaded',"
                "downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,last_seen_at=? "
                "WHERE candidate_id=?",
                (
                    title, extra["journal"], year, pmid, doi, metadata["authors"],
                    json.dumps(metadata, ensure_ascii=False), str(path), digest,
                    path.stat().st_size, now, extra["candidate_id"],
                ),
            )
            action = "updated"
        else:
            conn.execute(
                "INSERT INTO literature_candidates(candidate_id,search_id,source,external_id,pmid,doi,title,journal,year,authors,"
                "abstract_url,fulltext_url,open_access,metadata_json,first_seen_at,last_seen_at,status,fulltext_status,"
                "extraction_status,label_status,download_status,downloaded_path,downloaded_sha256,downloaded_bytes) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    extra["candidate_id"], "classifier_seed_20261106", "pmc_bioc_seed", pmcid,
                    pmid, doi, title, extra["journal"], year, metadata["authors"],
                    f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
                    f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/" if pmcid else "",
                    1, json.dumps(metadata, ensure_ascii=False), now, now, "discovered",
                    "downloaded", "pending", "pending", "downloaded", str(path), digest,
                    path.stat().st_size,
                ),
            )
            action = "inserted"
        inserted.append({"candidate_id": extra["candidate_id"], "title": title, "action": action})
    conn.commit()
    conn.close()
    print(json.dumps(inserted, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
