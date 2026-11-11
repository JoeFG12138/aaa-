"""Synchronize the curated peptide database into the native dist build.

The source database contains the latest manual cleanup for the local Chong
paper.  This script keeps all other native-library records, removes only
obvious prose/nucleotide false positives, and copies the cleaned Chong
candidate records together with their evidence and field proposals.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "inventory" / "gui_curation.sqlite"
TARGET = ROOT / "dist" / "TCR_pMHC_Workbench" / "data" / "inventory" / "gui_curation.sqlite"

STOPWORDS = {
    "PRESENTED", "IDENTIFIED", "CANONICAL", "NONCANONICAL", "PROTEOME", "SEQUENCE",
    "PEPTIDE", "PEPTIDES", "SUPPLEMENT", "SUPPLEMENTARY", "FIGURE", "NATURE",
    "COMMUNICATIONS", "MELANOMA", "PATIENT", "SAMPLE", "RESULTS", "METHODS",
    "EXPERIMENT", "VALIDATED", "CONFIRMED", "UNIQUE", "PROTEINS", "TRANSLATION",
    "TRANSCRIPT", "TRANSCRIPTS", "PROTEIN", "IMMUNOPEPTIDOMICS", "SPECTROMETRY",
    "MASS", "RIBO", "HUMAN", "TUMOR", "TUMOUR", "CANCER", "ARTICLE", "OPEN",
    "ANALYSIS", "ANALYSES", "EPIGENETIC", "TARGETING", "MANAGING", "PATIENTS",
    "REFERENCES", "ESTIMATE", "STEMCELL", "INTRODUCTION", "DISCUSSION", "CONCLUSION",
    "CONCLUSIONS", "ABSTRACT", "MATERIALS", "STATISTICAL", "SIGNIFICANT", "SIGNIFICANCE",
    "THERAPY", "THERAPEUTIC", "IMMUNE", "IMMUNITY", "ACTIVATED", "ACTIVATION", "FUNCTION",
    "FUNCTIONAL", "DATA", "DATABASE", "GENE", "GENES", "GENOMIC", "GENOME", "CANDIDATE",
    "OBSERVATION", "OBSERVATIONS", "SPECIFIC", "SPECIFICITY", "ASSOCIATED", "ASSOCIATION",
    "EXPRESSION", "EXPRESSED", "NORMAL", "CONTROL", "CONTROLS", "CELL", "CELLS", "TISSUE",
    "TISSUES", "CLINICAL", "MODEL", "MODELS", "FIG", "TABLE", "SUPPORTING", "ONLINE",
    "METHOD", "RESULT", "AUTHOR", "AUTHORS", "BACKGROUND", "PURPOSE", "FUNDING",
    "ACKNOWLEDGMENTS", "SUPPORT", "AVAILABLE", "ACCESS", "USING", "USED", "BASED",
    "INCLUDING", "INCLUDED", "SHARED", "KNOWN", "NOVEL", "SEVERAL", "TOTAL", "NUMBER",
    "NUMBERS", "VALUES", "VALUE", "WHEREAS", "WHICH", "THE", "AND", "FOR", "FROM", "WITH",
    "THIS", "THAT", "THOSE", "THESE", "WERE", "WAS", "ARE", "IS", "BE", "HAS", "HAVE",
    "HAD", "NOT", "BUT", "CAN", "MAY", "MIGHT", "THAN", "THEN", "ALSO", "MORE", "MOST",
    "OTHER", "SOME", "ALL", "OUR", "THEIR", "THEM", "THERE", "HERE", "INTO", "BETWEEN",
    "THROUGH", "WITHIN", "WITHOUT", "AFTER", "BEFORE", "DURING", "UNDER", "OVER", "UPON",
    "PER", "PRE", "POST", "IN", "ON", "OF", "TO", "BY", "AS", "AT", "OR", "AN", "A",
    "RNA", "DNA", "PCR", "QPCR", "PRIMER", "FORWARD", "REVERSE",
}

NUCLEIC_MARKERS = re.compile(
    r"\b(?:primer|primers|PCR|qPCR|RT-PCR|DNA|RNA|mRNA|cDNA|oligonucleotide|"
    r"forward|reverse|amplicon|nucleotide|base pair|\bbp\b|guide RNA|gRNA|"
    r"GenBank|plasmid|lentiCRISPR|Cas9)\b",
    re.IGNORECASE,
)


def rows(conn: sqlite3.Connection, table: str, where: str = "", params: tuple = ()):
    query = f"SELECT * FROM {table}" + (f" WHERE {where}" if where else "")
    return conn.execute(query, params).fetchall()


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def insert_rows(conn: sqlite3.Connection, table: str, source_rows: list[sqlite3.Row]) -> int:
    if not source_rows:
        return 0
    target_cols = columns(conn, table)
    source_cols = source_rows[0].keys()
    selected = [col for col in target_cols if col in source_cols]
    placeholders = ",".join("?" for _ in selected)
    sql = f"INSERT OR IGNORE INTO {table} ({','.join(selected)}) VALUES ({placeholders})"
    inserted = 0
    for item in source_rows:
        before = conn.total_changes
        conn.execute(sql, tuple(item[col] for col in selected))
        inserted += conn.total_changes - before
    return inserted


def payload(row: sqlite3.Row) -> dict:
    try:
        value = json.loads(row["payload_json"] or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def evidence_ids(row: sqlite3.Row, data: dict) -> set[str]:
    result: set[str] = set()
    for value in (row["evidence_ids"], row["classification_evidence_ids"], data.get("evidence_ids")):
        try:
            parsed = json.loads(value or "[]") if isinstance(value, str) else value
            if isinstance(parsed, list):
                result.update(str(item) for item in parsed if str(item).strip())
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return result


def is_false_candidate(row: sqlite3.Row, evidence_by_id: dict[str, sqlite3.Row]) -> tuple[bool, str, str]:
    data = payload(row)
    sequence = str(data.get("peptide_sequence") or data.get("peptide") or "").strip().upper()
    context_parts = [str(data.get(key) or "") for key in (
        "peptide_type", "research_use", "study_purpose", "original_origin_text",
        "assay", "assay_method", "experiment", "classification_quote",
    )]
    context_parts.extend(str(evidence_by_id[eid]["quote"] or "") for eid in evidence_ids(row, data) if eid in evidence_by_id)
    context = " ".join(context_parts)
    if sequence in STOPWORDS:
        return True, "prose_token", sequence
    if re.fullmatch(r"[ACGTN]{8,30}", sequence) and NUCLEIC_MARKERS.search(context):
        return True, "nucleic_acid_sequence", sequence
    return False, "", sequence


def delete_candidate_family(conn: sqlite3.Connection, candidate_ids: set[str], entity_ids: set[str], peptide_ids: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not candidate_ids and not entity_ids and not peptide_ids:
        return counts
    for table, column, values in (
        ("peptide_observation_links", "candidate_id", candidate_ids),
        ("peptide_observation_entities", "candidate_id", candidate_ids),
        ("field_proposals", "entity_id", entity_ids),
        ("candidate_observations", "candidate_id", candidate_ids),
        ("peptide_entities", "peptide_id", peptide_ids),
    ):
        if not values or table not in {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}: 
            continue
        placeholders = ",".join("?" for _ in values)
        counts[table] = conn.execute(f"DELETE FROM {table} WHERE {column} IN ({placeholders})", tuple(values)).rowcount
    return counts


def main() -> None:
    if not SOURCE.exists() or not TARGET.exists():
        raise SystemExit(f"Missing database: {SOURCE} or {TARGET}")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = TARGET.with_name(f"{TARGET.name}.before_sync_{timestamp}.bak")
    shutil.copy2(TARGET, backup)

    source = sqlite3.connect(SOURCE)
    target = sqlite3.connect(TARGET)
    source.row_factory = sqlite3.Row
    target.row_factory = sqlite3.Row
    source.execute("PRAGMA busy_timeout=30000")
    target.execute("PRAGMA busy_timeout=30000")
    source_evidence = {row["evidence_id"]: row for row in source.execute("SELECT * FROM evidence_items")}
    target_evidence = {row["evidence_id"]: row for row in target.execute("SELECT * FROM evidence_items")}

    target_candidates = rows(target, "candidate_observations", "data_profile=?", ("peptide_observation",))
    remove_ids: set[str] = set()
    remove_entities: set[str] = set()
    remove_peptides: set[str] = set()
    reasons: dict[str, int] = {}
    removed_sequences: list[dict] = []
    for row in target_candidates:
        false, reason, sequence = is_false_candidate(row, target_evidence)
        if not false:
            continue
        data = payload(row)
        remove_ids.add(row["candidate_id"])
        if data.get("entity_id"):
            remove_entities.add(str(data["entity_id"]))
        if data.get("peptide_id"):
            remove_peptides.add(str(data["peptide_id"]))
        reasons[reason] = reasons.get(reason, 0) + 1
        removed_sequences.append({"candidate_id": row["candidate_id"], "study_id": row["study_id"], "sequence": sequence, "reason": reason})

    chong_rows = rows(source, "candidate_observations", "study_id=?", ("LOCAL:Chong_2020_noncanonical_peptides_NatCommun.pdf",))
    chong_ids = {row["candidate_id"] for row in chong_rows}
    chong_data = [payload(row) for row in chong_rows]
    chong_entities = {str(data["entity_id"]) for data in chong_data if data.get("entity_id")}
    chong_peptides = {str(data["peptide_id"]) for data in chong_data if data.get("peptide_id")}
    chong_runs = {str(row["run_id"]) for row in chong_rows if row["run_id"]}
    chong_evidence_ids: set[str] = set()
    for row, data in zip(chong_rows, chong_data):
        chong_evidence_ids.update(evidence_ids(row, data))

    # Replace any prior copy of this local paper before inserting the curated one.
    old_chong = rows(target, "candidate_observations", "study_id=?", ("LOCAL:Chong_2020_noncanonical_peptides_NatCommun.pdf",))
    old_ids = {row["candidate_id"] for row in old_chong}
    old_entities = {str(payload(row).get("entity_id")) for row in old_chong if payload(row).get("entity_id")}
    old_peptides = {str(payload(row).get("peptide_id")) for row in old_chong if payload(row).get("peptide_id")}

    target.execute("BEGIN")
    try:
        deletion = delete_candidate_family(target, remove_ids | old_ids, remove_entities | old_entities, remove_peptides | old_peptides)

        # Copy the curated local paper's entities, candidates, links, proposals,
        # evidence, and runtime provenance.  INSERT OR IGNORE makes reruns safe.
        entity_rows = rows(source, "peptide_entities", f"peptide_id IN ({','.join('?' for _ in chong_peptides)})", tuple(chong_peptides)) if chong_peptides else []
        insert_counts = {"peptide_entities": insert_rows(target, "peptide_entities", entity_rows)}
        insert_counts["candidate_observations"] = insert_rows(target, "candidate_observations", chong_rows)
        proposal_rows = rows(source, "field_proposals", f"entity_id IN ({','.join('?' for _ in chong_entities)})", tuple(chong_entities)) if chong_entities else []
        insert_counts["field_proposals"] = insert_rows(target, "field_proposals", proposal_rows)
        for table, column, values in (
            ("peptide_observation_entities", "candidate_id", chong_ids),
            ("peptide_observation_links", "candidate_id", chong_ids),
            ("evidence_items", "evidence_id", chong_evidence_ids),
            ("agent_runs", "run_id", chong_runs),
            ("agent_runtime_events", "run_id", chong_runs),
            ("agent_tasks", "run_id", chong_runs),
        ):
            if not values:
                continue
            source_rows = rows(source, table, f"{column} IN ({','.join('?' for _ in values)})", tuple(values))
            insert_counts[table] = insert_rows(target, table, source_rows)
        target.commit()
    except Exception:
        target.rollback()
        raise

    # Ensure the native schema has the current extraction-state field before
    # the next application startup.
    if "extraction_status" not in columns(target, "candidate_observations"):
        target.execute("ALTER TABLE candidate_observations ADD COLUMN extraction_status TEXT NOT NULL DEFAULT 'completed'")
        target.commit()

    integrity = target.execute("PRAGMA integrity_check").fetchone()[0]
    report = {
        "backup": str(backup),
        "removed_false_candidates": len(remove_ids),
        "removed_by_reason": reasons,
        "removed_sequences": removed_sequences,
        "curated_chong_candidates": len(chong_rows),
        "curated_chong_unique_sequences": len({str(data.get("peptide_sequence") or data.get("peptide") or "").upper() for data in chong_data}),
        "deletion_counts": deletion,
        "insert_counts": insert_counts,
        "target_candidate_count": target.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0],
        "target_peptide_observation_count": target.execute("SELECT COUNT(*) FROM candidate_observations WHERE data_profile='peptide_observation'").fetchone()[0],
        "integrity_check": integrity,
    }
    report_path = TARGET.with_name("database_sync_report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    source.close()
    target.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
