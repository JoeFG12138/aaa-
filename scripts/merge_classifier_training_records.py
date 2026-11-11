"""Merge audited peptide-origin training records from an older workbench DB.

Only completed, non-debug Agent runs with a valid peptide sequence, a known
five-class label, and stored classification evidence are imported. Existing
paper/sequence records are left untouched, so this script is idempotent.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any


CLASS_KEYS = {
    "point_mutation",
    "frameshift_mutation",
    "protein_specific_modification",
    "noncoding_region_encoded",
    "canonical_protein_derived",
}


def _json(value: Any, default: Any) -> Any:
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError, json.JSONDecodeError):
        return default
    return parsed


def _sequence(payload: dict[str, Any]) -> str:
    value = str(payload.get("peptide_sequence") or payload.get("peptide") or "")
    return re.sub(r"[^A-Z]", "", value.upper())


def _evidence_ids(row: sqlite3.Row, payload: dict[str, Any]) -> list[str]:
    value = row["classification_evidence_ids"] or payload.get("classification_evidence_ids") or []
    parsed = _json(value, value if isinstance(value, list) else [])
    if not isinstance(parsed, list):
        return []
    return list(dict.fromkeys(str(item).strip() for item in parsed if str(item).strip()))


def _has_semantic_support(label: str, quote: str, payload: dict[str, Any]) -> bool:
    text = " ".join((quote, str(payload.get("original_origin_text") or ""))).lower()
    if label == "point_mutation":
        return bool(re.search(
            r"\b(?:g\d+[a-z]|[a-z]\d+[a-z]|p\.[a-z]\d+[a-z]|mutation|mutant|variant|neoepitope)\b",
            text,
            re.I,
        ))
    if label == "protein_specific_modification":
        return bool(re.search(
            r"phosph|acetyl|glycosyl|citrull|post[- ]?translational|modified|modification|p[sty]",
            text,
            re.I,
        ))
    if label == "frameshift_mutation":
        marker = r"frameshift|frame[- ]?shift|indel|insertion[- ]?deletion|reading[- ]?frame|microsatellite instability|\bmsi(?:[- ]?h)?\b"
        return _has_local_semantic_support(text, payload, marker)
    if label == "noncoding_region_encoded":
        marker = r"non[- ]?coding|lncrna|long non[- ]?coding|uorf|dorf|altorf|alternative (?:open reading frame|orf)|cryptic (?:open reading frame|orf)|noncanonical (?:open reading frame|orf)|overlapping orf|circRNA|pseudogene|transposable element|endogenous retrovirus|endogenous retroviral|long terminal repeat|\bltr\b|\bherv\b|\bte[- ]derived\b"
        return _has_local_semantic_support(text, payload, marker)
    if label == "canonical_protein_derived":
        return bool(re.search(
            r"derived|wild[- ]?type|canonical|source protein|protein-derived|encoded by|\bgene\b|\bprotein\b",
            text,
            re.I,
        ))
    return False


def _has_local_semantic_support(text: str, payload: dict[str, Any], marker: str) -> bool:
    """Require an origin marker near this record's sequence.

    Historical source-label passes sometimes put an unrelated mutation from a
    review table in ``original_origin_text``.  A paper-level marker alone is
    therefore insufficient for rare-origin training labels.
    """
    sequence = _sequence(payload).lower()
    if not sequence:
        return False
    positions = [match.start() for match in re.finditer(re.escape(sequence), text, re.I)]
    if not positions:
        return False
    for position in positions:
        window = text[max(0, position - 260): position + len(sequence) + 260]
        if re.search(marker, window, re.I):
            return True
    return False


def _compact_run_output(raw: str, selected_entities: set[str], selected_sequences: set[str]) -> str:
    output = _json(raw, {})
    if not isinstance(output, dict):
        output = {}
    compact: dict[str, Any] = {
        key: output.get(key)
        for key in (
            "status", "run_id", "data_profile", "source_reference", "source_path",
            "document_agent_session", "compact_peptide_session", "local_extraction",
            "hybrid_extraction", "model_used", "model_groups", "model_completed_groups",
            "model_group_failures", "message", "reasoning_summary",
            "_extraction_checkpoint",
        )
        if key in output
    }
    proposals = output.get("proposals")
    if isinstance(proposals, list):
        compact["proposals"] = [
            item for item in proposals
            if isinstance(item, dict)
            and (
                str(item.get("entity_id") or "") in selected_entities
                or _sequence({"peptide_sequence": item.get("proposed_value")}) in selected_sequences
            )
        ]
    return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))


def _checkpoint_evidence_ids(output_json: str) -> set[str]:
    output = _json(output_json, {})
    if not isinstance(output, dict):
        return set()
    result: set[str] = set()
    checkpoint = output.get("_extraction_checkpoint")
    for block in checkpoint.get("completed_blocks", []) if isinstance(checkpoint, dict) else []:
        if isinstance(block, dict):
            result.update(str(item).strip() for item in block.get("evidence_ids", []) if str(item).strip())
    for item in output.get("proposals", []) if isinstance(output.get("proposals"), list) else []:
        if isinstance(item, dict):
            result.update(str(value).strip() for value in item.get("evidence_ids", []) if str(value).strip())
    return result


def _normalise_doi(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text)
    return text.rstrip(".,;)")


def merge(source_path: Path, target_path: Path, allowed_classes: set[str] | None = None,
          candidate_ids: set[str] | None = None) -> dict[str, Any]:
    source = sqlite3.connect(source_path)
    source.row_factory = sqlite3.Row
    target = sqlite3.connect(target_path)
    target.row_factory = sqlite3.Row
    target.execute("PRAGMA foreign_keys=ON")

    source_studies = {
        str(row["study_id"]): row
        for row in source.execute("SELECT study_id,pmid,doi,title,journal,year,source_url,status,updated_at FROM studies")
    }
    target_by_pmid = {
        str(row["pmid"]).strip(): str(row["study_id"])
        for row in target.execute("SELECT study_id,pmid FROM studies")
        if str(row["pmid"] or "").strip()
    }
    target_by_doi = {
        _normalise_doi(row["doi"]): str(row["study_id"])
        for row in target.execute("SELECT study_id,doi FROM studies")
        if _normalise_doi(row["doi"])
    }

    current_keys: set[tuple[str, str]] = set()
    for row in target.execute("SELECT study_id,payload_json FROM candidate_observations WHERE data_profile='peptide_observation'"):
        payload = _json(row["payload_json"], {})
        if isinstance(payload, dict):
            seq = _sequence(payload)
            if seq:
                current_keys.add((str(row["study_id"] or ""), seq))
    current_candidate_ids = {str(row[0]) for row in target.execute("SELECT candidate_id FROM candidate_observations")}
    current_run_ids = {str(row[0]) for row in target.execute("SELECT run_id FROM agent_runs")}
    current_evidence_ids = {str(row[0]) for row in target.execute("SELECT evidence_id FROM evidence_items")}

    rows = source.execute(
        """
        SELECT c.*, r.status AS run_status, r.provider, r.model, r.output_json AS run_output
        FROM candidate_observations c
        LEFT JOIN agent_runs r ON r.run_id=c.run_id
        WHERE c.data_profile='peptide_observation'
          AND c.provisional_class IN (
            'point_mutation', 'frameshift_mutation',
            'protein_specific_modification', 'noncoding_region_encoded',
            'canonical_protein_derived'
          )
          AND c.study_id <> 'DEBUG_COMPACT_CODEBESTIE_20261029'
        ORDER BY c.created_at, c.candidate_id
        """
    ).fetchall()

    selected: list[tuple[sqlite3.Row, dict[str, Any], str, list[str]]] = []
    stats: Counter[str] = Counter()
    seen_keys = set(current_keys)
    for row in rows:
        if candidate_ids is not None and str(row["candidate_id"]) not in candidate_ids:
            stats["skipped_candidate_filter"] += 1
            continue
        if allowed_classes is not None and str(row["provisional_class"] or "") not in allowed_classes:
            stats["skipped_class_filter"] += 1
            continue
        if str(row["run_status"] or "").lower() != "completed":
            stats["skipped_run_status"] += 1
            continue
        payload = _json(row["payload_json"], {})
        if not isinstance(payload, dict):
            payload = {}
        sequence = _sequence(payload)
        label = str(row["provisional_class"] or "").strip()
        quote = str(row["classification_quote"] or payload.get("classification_quote") or "").strip()
        locator = str(row["classification_locator"] or payload.get("classification_locator") or "").strip()
        evidence_ids = _evidence_ids(row, payload)
        if len(sequence) < 6:
            stats["skipped_sequence"] += 1
            continue
        if not quote or not locator or not evidence_ids:
            stats["skipped_missing_classification_evidence"] += 1
            continue
        if not _has_semantic_support(label, quote, payload):
            stats["skipped_weak_semantic_support"] += 1
            continue
        source_study = source_studies.get(str(row["study_id"]))
        target_study = ""
        if source_study and str(source_study["pmid"] or "").strip():
            target_study = target_by_pmid.get(str(source_study["pmid"]).strip(), "")
        if not target_study and source_study:
            target_study = target_by_doi.get(_normalise_doi(source_study["doi"]), "")
        target_study = target_study or str(row["study_id"])
        key = (target_study, sequence)
        if str(row["candidate_id"]) in current_candidate_ids or key in seen_keys:
            stats["skipped_duplicate"] += 1
            continue
        missing_evidence = [
            evidence_id for evidence_id in evidence_ids
            if not source.execute("SELECT 1 FROM evidence_items WHERE evidence_id=?", (evidence_id,)).fetchone()
        ]
        if missing_evidence:
            stats["skipped_missing_evidence_rows"] += 1
            continue
        selected.append((row, payload, target_study, evidence_ids))
        seen_keys.add(key)

    selected_run_ids = {str(row["run_id"]) for row, _, _, _ in selected if str(row["run_id"] or "")}
    run_outputs: dict[str, str] = {}
    selected_entities: dict[str, set[str]] = {run_id: set() for run_id in selected_run_ids}
    selected_sequences: dict[str, set[str]] = {run_id: set() for run_id in selected_run_ids}
    for row, payload, _, _ in selected:
        run_id = str(row["run_id"] or "")
        selected_entities.setdefault(run_id, set()).add(str(payload.get("entity_id") or ""))
        selected_sequences.setdefault(run_id, set()).add(_sequence(payload))
    for run_id in selected_run_ids:
        run_row = source.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
        run_outputs[run_id] = _compact_run_output(
            str(run_row[0] or "{}") if run_row else "{}",
            selected_entities.get(run_id, set()), selected_sequences.get(run_id, set()),
        )

    evidence_to_copy: set[str] = set()
    for run_id, output in run_outputs.items():
        evidence_to_copy.update(_checkpoint_evidence_ids(output))
    for _, _, _, evidence_ids in selected:
        evidence_to_copy.update(evidence_ids)

    target.execute("BEGIN")
    inserted = Counter()
    for row, payload, target_study, _ in selected:
        source_study = source_studies.get(str(row["study_id"]))
        if not target.execute("SELECT 1 FROM studies WHERE study_id=?", (target_study,)).fetchone() and source_study:
            target.execute(
                "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (target_study, source_study["pmid"], source_study["doi"], source_study["title"], source_study["journal"], source_study["year"], source_study["source_url"], source_study["status"], source_study["updated_at"]),
            )
            inserted["studies"] += 1

    for run_id in selected_run_ids:
        if run_id in current_run_ids:
            continue
        old = source.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
        if not old:
            continue
        columns = [item[1] for item in target.execute("PRAGMA table_info(agent_runs)")]
        values = [run_outputs[run_id] if column == "output_json" else old[column] for column in columns]
        target.execute(
            f"INSERT INTO agent_runs({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            values,
        )
        inserted["agent_runs"] += 1

    old_study_by_evidence: dict[str, str] = {}
    for evidence_id in evidence_to_copy:
        if evidence_id in current_evidence_ids:
            continue
        old = source.execute("SELECT * FROM evidence_items WHERE evidence_id=?", (evidence_id,)).fetchone()
        if not old:
            continue
        source_study_id = str(old["study_id"] or "")
        source_study = source_studies.get(source_study_id)
        target_study = ""
        if source_study and str(source_study["pmid"] or "").strip():
            target_study = target_by_pmid.get(str(source_study["pmid"]).strip(), "")
        if not target_study and source_study:
            target_study = target_by_doi.get(_normalise_doi(source_study["doi"]), "")
        target_study = target_study or source_study_id
        if not target.execute("SELECT 1 FROM studies WHERE study_id=?", (target_study,)).fetchone() and source_study:
            target.execute(
                "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (target_study, source_study["pmid"], source_study["doi"], source_study["title"], source_study["journal"], source_study["year"], source_study["source_url"], source_study["status"], source_study["updated_at"]),
            )
            inserted["studies"] += 1
        columns = [item[1] for item in target.execute("PRAGMA table_info(evidence_items)")]
        values = [target_study if column == "study_id" else old[column] for column in columns]
        try:
            target.execute(
                f"INSERT INTO evidence_items({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                values,
            )
        except sqlite3.IntegrityError:
            stats["skipped_evidence_foreign_key"] += 1
            continue
        inserted["evidence_items"] += 1

    candidate_columns = [item[1] for item in target.execute("PRAGMA table_info(candidate_observations)")]
    for row, payload, target_study, _ in selected:
        run_id = str(row["run_id"] or "")
        if run_id and not target.execute("SELECT 1 FROM agent_runs WHERE run_id=?", (run_id,)).fetchone():
            stats["skipped_missing_run_after_copy"] += 1
            continue
        if not target.execute("SELECT 1 FROM studies WHERE study_id=?", (target_study,)).fetchone():
            stats["skipped_missing_study_after_copy"] += 1
            continue
        class_evidence = _evidence_ids(row, payload)
        if any(
            not target.execute("SELECT 1 FROM evidence_items WHERE evidence_id=?", (evidence_id,)).fetchone()
            for evidence_id in class_evidence
        ):
            stats["skipped_classification_evidence_not_copied"] += 1
            continue
        payload["study_id"] = target_study
        payload["provisional_class"] = str(row["provisional_class"])
        payload["classification_status"] = str(row["classification_status"] or payload.get("classification_status") or "pending")
        payload["classification_basis"] = str(row["classification_basis"] or payload.get("classification_basis") or "inferred")
        payload["classification_confidence"] = str(row["classification_confidence"] or payload.get("classification_confidence") or "unknown")
        values_by_column = {column: row[column] for column in candidate_columns if column in row.keys()}
        values_by_column["study_id"] = target_study
        values_by_column["payload_json"] = json.dumps(payload, ensure_ascii=False)
        values_by_column["extraction_status"] = "completed"
        values = [values_by_column.get(column, "") for column in candidate_columns]
        target.execute(
            f"INSERT INTO candidate_observations({','.join(candidate_columns)}) VALUES ({','.join('?' for _ in candidate_columns)})",
            values,
        )
        inserted["candidate_observations"] += 1
    target.commit()
    source.close()
    target.close()
    return {
        "selected": len(selected),
        "inserted": dict(inserted),
        "skipped": dict(stats),
        "target": str(target_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="dist_latest/TCR_pMHC_Workbench_latest/data/inventory/gui_curation.sqlite")
    parser.add_argument("--target", default="data/inventory/gui_curation.sqlite")
    parser.add_argument(
        "--classes", default="",
        help="comma-separated origin classes to import; omit to import all eligible classes",
    )
    parser.add_argument(
        "--candidate-ids", default="",
        help="comma-separated source candidate IDs to import; omit to use all eligible records",
    )
    args = parser.parse_args()
    allowed = {
        value.strip() for value in str(args.classes or "").split(",")
        if value.strip()
    } or None
    unknown = (allowed or set()) - CLASS_KEYS
    if unknown:
        parser.error(f"unknown classes: {', '.join(sorted(unknown))}")
    candidate_ids = {
        value.strip() for value in str(args.candidate_ids or "").split(",")
        if value.strip()
    } or None
    print(json.dumps(merge(Path(args.source), Path(args.target), allowed, candidate_ids), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
