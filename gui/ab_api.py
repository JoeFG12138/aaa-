"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_api. Import through gui.agent_backend for stability.
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import html
from collections import defaultdict
from io import BytesIO
import json
import os
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import requests

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

if __package__:
    from .ab_core import ACTIVE_RECORD_SQL, ACTIVE_RECORD_STATUS, ANTIGEN_CLASSES, ANTIGEN_EVIDENCE_TAGS, DATA, DB, EVIDENCE_TAGS, LEGACY_LABEL_TO_BUILTIN, MODEL_PRESETS, MUTATION_MAPPING_ALLOWED_SCOPES, MUTATION_MAPPING_EXCLUSIONS, MUTATION_MAPPING_SQL_WHERE, PEPTIDE_CLASSIFICATION_CLASSES, PEPTIDE_CLASSIFICATION_PARENTS, PEPTIDE_CLASSIFICATION_VERSION, SCORE_FIELDS, SOURCE_TYPES, SUPERSEDED_RECORD_STATUS, _LITERATURE_PROGRESS_DEFAULTS, _literature_cache_dir, _normalise_peptide_classification, connect, stable_id, utc_now
else:  # pragma: no cover - top-level module import
    from ab_core import ACTIVE_RECORD_SQL, ACTIVE_RECORD_STATUS, ANTIGEN_CLASSES, ANTIGEN_EVIDENCE_TAGS, DATA, DB, EVIDENCE_TAGS, LEGACY_LABEL_TO_BUILTIN, MODEL_PRESETS, MUTATION_MAPPING_ALLOWED_SCOPES, MUTATION_MAPPING_EXCLUSIONS, MUTATION_MAPPING_SQL_WHERE, PEPTIDE_CLASSIFICATION_CLASSES, PEPTIDE_CLASSIFICATION_PARENTS, PEPTIDE_CLASSIFICATION_VERSION, SCORE_FIELDS, SOURCE_TYPES, SUPERSEDED_RECORD_STATUS, _LITERATURE_PROGRESS_DEFAULTS, _literature_cache_dir, _normalise_peptide_classification, connect, stable_id, utc_now

if __package__:
    from .ab_curation import _canonical_source_type, _document_agent_read_payload, _document_agent_tool_schemas, _iter_source_rows, _normalise_evidence_tags, _peptide_ai_candidates, _peptide_ai_groups, _peptide_origin_training_examples, _refresh_unconfirmed_peptide_classifier_suggestions, _supersede_study_observations, enqueue_task, execute_agent_tool, harvest_literature, list_literature_candidates_for_processing, list_literature_searches, mark_proposals_published, mutation_mapping_exclusion, normalize_import_row, publish_candidate_observation, publish_proposals, publish_score, register_document_agent_session, save_label_definition, search_master_all_sources_page, simplify_literature_query, simplify_local_query, validate_import_row
else:  # pragma: no cover - top-level module import
    from ab_curation import _canonical_source_type, _document_agent_read_payload, _document_agent_tool_schemas, _iter_source_rows, _normalise_evidence_tags, _peptide_ai_candidates, _peptide_ai_groups, _peptide_origin_training_examples, _refresh_unconfirmed_peptide_classifier_suggestions, _supersede_study_observations, enqueue_task, execute_agent_tool, harvest_literature, list_literature_candidates_for_processing, list_literature_searches, mark_proposals_published, mutation_mapping_exclusion, normalize_import_row, publish_candidate_observation, publish_proposals, publish_score, register_document_agent_session, save_label_definition, search_master_all_sources_page, simplify_literature_query, simplify_local_query, validate_import_row

if __package__:
    from .ab_documents import _document_agent_session, _is_inflight_model_error, _is_retryable_model_error, _literature_sources, _merge_chunk_results, _mutation_mapping_scope_of, _mutation_mapping_triad_of, count_local_records, filter_unprocessed_literature_items, save_extraction_checkpoint, save_literature_search, search_pubmed_articles
else:  # pragma: no cover - top-level module import
    from ab_documents import _document_agent_session, _is_inflight_model_error, _is_retryable_model_error, _literature_sources, _merge_chunk_results, _mutation_mapping_scope_of, _mutation_mapping_triad_of, count_local_records, filter_unprocessed_literature_items, save_extraction_checkpoint, save_literature_search, search_pubmed_articles

if __package__:
    from .ab_literature import _emit_agent_event, _fill_missing_label_entities, _fill_missing_proposal_entities, _is_model_timeout_error, _local_peptide_extraction, _normalise_antigen_class, _normalise_antigen_evidence_tags, _peptide_global_origin_context, _record_download_attempt, create_run, finish_run, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent, save_agent_label_suggestions, save_agent_new_label_proposals, save_agent_proposals, save_agent_score_suggestions, search_candidate_observations_page, search_imported_records, search_literature_candidates_page, search_literature_observation_page, search_observations, search_records
else:  # pragma: no cover - top-level module import
    from ab_literature import _emit_agent_event, _fill_missing_label_entities, _fill_missing_proposal_entities, _is_model_timeout_error, _local_peptide_extraction, _normalise_antigen_class, _normalise_antigen_evidence_tags, _peptide_global_origin_context, _record_download_attempt, create_run, finish_run, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent, save_agent_label_suggestions, save_agent_new_label_proposals, save_agent_proposals, save_agent_score_suggestions, search_candidate_observations_page, search_imported_records, search_literature_candidates_page, search_literature_observation_page, search_observations, search_records

if __package__:
    from .ab_modelio import ModelRequestPaused, OpenAIProvider, _classification_fields, _normalise_agent_output, _normalise_classification_status, _normalise_extraction_status, _peptide_origin_classifier_artifact_dir, _persist_downloaded_evidence, default_base_url_for_provider, default_model_for_provider, list_label_definitions, literature_data_profile, normalize_openai_base_url, pubmed_abstract_url, save_label_assignment
else:  # pragma: no cover - top-level module import
    from ab_modelio import ModelRequestPaused, OpenAIProvider, _classification_fields, _normalise_agent_output, _normalise_classification_status, _normalise_extraction_status, _peptide_origin_classifier_artifact_dir, _persist_downloaded_evidence, default_base_url_for_provider, default_model_for_provider, list_label_definitions, literature_data_profile, normalize_openai_base_url, pubmed_abstract_url, save_label_assignment

def local_lookup_query_for_search(query: str) -> str:
    """Convert a broad literature query into a safe local lookup key.

    External indexes accept Boolean syntax and synonyms, while the local CSV
    search is a literal substring lookup.  Passing the whole Boolean query to
    SQLite/CSV would return nothing, so broad searches intentionally browse a
    bounded first page of all local records.  Concrete identifiers remain
    selective and use the literal key.
    """
    value = simplify_local_query(query)
    if not value:
        return ""
    compact = value.lower().replace(" ", "")
    if any(operator in compact for operator in ("(tcr", " or ", " and ", "pmhc", "t-cellreceptor")):
        return ""
    if len(value) > 120:
        identifiers = re.findall(
            r"(?:PMID\s*[:：]?\s*\d{5,}|10\.\d{4,9}/\S+|pair[_ -]?[A-Za-z0-9_-]{6,}|[A-Z][A-Z0-9*:_-]{4,})",
            value, flags=re.IGNORECASE,
        )
        return identifiers[0] if identifiers else ""
    return value

def preview_source_file(path: str, limit: int = 20, mapping: dict[str, str] | None = None,
                       source_type: str = "database", journal: str = "",
                       evidence_tags: list[str] | None = None,
                       antigen_evidence_tags: list[str] | None = None) -> dict[str, Any]:
    """Read headers and a small preview without writing any data."""
    candidate = Path(path).expanduser().resolve()
    if not candidate.exists() or not candidate.is_file():
        raise FileNotFoundError(str(candidate))
    headers, source_rows = _iter_source_rows(candidate)
    rows = []
    for raw in source_rows:
        normalized = normalize_import_row(raw, mapping)
        normalized["source_type"] = _canonical_source_type(normalized.get("source_type"), source_type)
        normalized["journal"] = normalized.get("journal", "").strip() or journal.strip()
        normalized["evidence_tags"] = _normalise_evidence_tags(normalized.get("evidence_tags"), [])
        if not normalized["evidence_tags"]:
            normalized["evidence_tags"] = list(evidence_tags or [])
        normalized["antigen_evidence_tags"] = _normalise_antigen_evidence_tags(
            normalized.get("antigen_evidence_tags"), normalized.get("antigen_description", ""),
        ) or list(antigen_evidence_tags or [])
        pair_values = [normalized.get("tcr_alpha_cdr3", ""), normalized.get("tcr_beta_cdr3", ""), normalized.get("peptide", ""), normalized.get("mhc_allele", "")]
        pair_key = stable_id("pair", "|".join(pair_values)) if any(pair_values) else ""
        normalized["pair_key"] = pair_key
        normalized["validation_flags"] = validate_import_row(normalized, pair_key)
        rows.append({"raw": raw, "normalized": normalized})
        if len(rows) >= max(1, min(limit, 100)):
            break
    return {"path": str(candidate), "headers": headers, "preview": rows}

def import_source_file(path: str, source_database: str = "", release: str = "",
                      mapping: dict[str, str] | None = None,
                      source_type: str = "database", journal: str = "",
                      evidence_tags: list[str] | None = None,
                      antigen_evidence_tags: list[str] | None = None) -> dict[str, Any]:
    """Import a CSV/TSV/XLSX into versioned local tables while preserving every raw row."""
    candidate = Path(path).expanduser().resolve()
    if not candidate.exists() or not candidate.is_file():
        raise FileNotFoundError(str(candidate))
    if candidate.suffix.lower() not in {".csv", ".tsv", ".xlsx"}:
        raise ValueError("首版导入支持 CSV、TSV 和 XLSX。")
    source_type = (source_type or "database").strip().lower()
    if source_type not in SOURCE_TYPES:
        raise ValueError("source_type 必须是 database 或 literature")
    journal = (journal or "").strip()
    evidence_tags = [tag for tag in (evidence_tags or []) if tag in EVIDENCE_TAGS]
    antigen_evidence_tags = [tag for tag in (antigen_evidence_tags or []) if tag in ANTIGEN_EVIDENCE_TAGS]
    digest = hashlib.sha256()
    with candidate.open("rb") as binary:
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            digest.update(chunk)
    sha256 = digest.hexdigest()
    source_database = source_database.strip() or candidate.stem
    conn = connect()
    existing = conn.execute(
        "SELECT batch_id,row_count,status,source_database,release,source_type,journal,default_evidence_tags,default_antigen_evidence_tags,mapping_json FROM import_batches WHERE path=? AND sha256=?",
        (str(candidate), sha256),
    ).fetchone()
    resumed = False
    if existing and existing["status"] == "completed":
        conn.close()
        return {"status": "duplicate", "batch_id": existing["batch_id"], "row_count": existing["row_count"], "message": "相同路径和 SHA-256 已完成导入"}
    if existing:
        resumed = True
        batch_id = existing["batch_id"]
        source_database = existing["source_database"] or source_database
        release = existing["release"] or release.strip()
        source_type = existing["source_type"] or source_type
        journal = existing["journal"] or journal
        try:
            saved_tags = json.loads(existing["default_evidence_tags"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            saved_tags = []
        evidence_tags = [tag for tag in saved_tags if tag in EVIDENCE_TAGS] or evidence_tags
        try:
            saved_antigen_tags = json.loads(existing["default_antigen_evidence_tags"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            saved_antigen_tags = []
        antigen_evidence_tags = [tag for tag in saved_antigen_tags if tag in ANTIGEN_EVIDENCE_TAGS] or antigen_evidence_tags
        if not mapping:
            try:
                mapping = json.loads(existing["mapping_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                mapping = {}
        row_count = int(conn.execute("SELECT COUNT(*) FROM imported_records WHERE batch_id=?", (batch_id,)).fetchone()[0])
        start_after = int(conn.execute("SELECT COALESCE(MAX(row_number),1) FROM imported_records WHERE batch_id=?", (batch_id,)).fetchone()[0])
        conn.execute(
            "UPDATE import_batches SET status=?,error=?,finished_at=NULL WHERE batch_id=?",
            ("running", "", batch_id),
        )
    else:
        batch_id = stable_id("batch", f"{candidate}|{sha256}")
        conn.execute(
            "INSERT INTO import_batches(batch_id,source_database,release,path,sha256,row_count,status,header_json,mapping_json,error,created_at,source_type,journal,default_evidence_tags,default_antigen_evidence_tags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (batch_id, source_database, release.strip(), str(candidate), sha256, 0, "running", "[]", json.dumps(mapping or {}, ensure_ascii=False), "", utc_now(), source_type, journal, json.dumps(evidence_tags, ensure_ascii=False), json.dumps(antigen_evidence_tags, ensure_ascii=False)),
        )
        row_count = 0
        start_after = 1
    conn.execute(
        "INSERT OR REPLACE INTO source_files(file_id,source_database,release,path,url,sha256,imported_at) VALUES (?,?,?,?,?,?,?)",
        (stable_id("file", str(candidate)), source_database, release.strip(), str(candidate), "", sha256, utc_now()),
    )
    conn.commit()
    headers = []
    try:
        headers, source_rows = _iter_source_rows(candidate)
        pending = []
        for row_number, raw in enumerate(source_rows, start=2):
            if row_number <= start_after:
                continue
            raw_values = {key: str(value or "") for key, value in raw.items()}
            normalized = normalize_import_row(raw_values, mapping)
            row_journal = normalized.get("journal", "").strip() or journal
            row_source_type = _canonical_source_type(normalized.get("source_type"), source_type)
            row_source_database = normalized.get("source_database", "").strip() or source_database
            row_evidence_tags = _normalise_evidence_tags(normalized.get("evidence_tags"), evidence_tags)
            normalized["journal"] = row_journal
            normalized["source_type"] = row_source_type
            normalized["source_database"] = row_source_database
            normalized["evidence_tags"] = row_evidence_tags
            normalized["antigen_evidence_tags"] = _normalise_antigen_evidence_tags(
                normalized.get("antigen_evidence_tags"), normalized.get("antigen_description", ""),
            ) or list(antigen_evidence_tags)
            pair_values = [normalized["tcr_alpha_cdr3"], normalized["tcr_beta_cdr3"], normalized["peptide"], normalized["mhc_allele"]]
            pair_key = stable_id("pair", "|".join(pair_values)) if any(pair_values) else ""
            validation_flags = validate_import_row(normalized, pair_key)
            normalized["validation_flags"] = validation_flags
            record_id = stable_id("import_record", f"{batch_id}|{row_number}")
            pending.append((record_id, batch_id, row_number, normalized["source_record_id"], pair_key,
                            json.dumps(raw_values, ensure_ascii=False), json.dumps({**normalized, "pair_key": pair_key}, ensure_ascii=False),
                            row_source_database, row_source_type, row_journal, json.dumps(row_evidence_tags, ensure_ascii=False), json.dumps(validation_flags, ensure_ascii=False), utc_now()))
            row_count += 1
            if len(pending) >= 1000:
                conn.executemany("INSERT INTO imported_records(record_id,batch_id,row_number,source_record_id,pair_key,raw_json,normalized_json,source_database,source_type,journal,evidence_tags,validation_flags,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", pending)
                conn.commit()
                pending = []
        if pending:
            conn.executemany("INSERT INTO imported_records(record_id,batch_id,row_number,source_record_id,pair_key,raw_json,normalized_json,source_database,source_type,journal,evidence_tags,validation_flags,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", pending)
        conn.execute(
            "UPDATE import_batches SET row_count=?,status=?,header_json=?,finished_at=? WHERE batch_id=?",
            (row_count, "completed", json.dumps(headers, ensure_ascii=False), utc_now(), batch_id),
        )
        conn.commit()
        return {"status": "completed", "batch_id": batch_id, "row_count": row_count, "sha256": sha256, "source_database": source_database, "source_type": source_type, "journal": journal, "evidence_tags": evidence_tags, "review_status": "pending", "resumed": resumed}
    except Exception as exc:
        conn.rollback()
        committed_count = int(conn.execute("SELECT COUNT(*) FROM imported_records WHERE batch_id=?", (batch_id,)).fetchone()[0])
        conn.execute("UPDATE import_batches SET row_count=?,status=?,error=?,header_json=?,finished_at=? WHERE batch_id=?",
                     (committed_count, "failed", str(exc), json.dumps(headers, ensure_ascii=False), utc_now(), batch_id))
        conn.commit()
        raise
    finally:
        conn.close()

def list_import_batches(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute("SELECT * FROM import_batches ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def list_import_records(batch_id: str, limit: int = 500, offset: int = 0,
                        source_type: str = "", journal: str = "",
                        evidence_tags: list[str] | None = None,
                        review_status: str = "", antigen_class: str = "",
                        antigen_evidence_tags: list[str] | None = None) -> list[dict[str, Any]]:
    conn = connect()
    clauses = []
    params: list[Any] = []
    if batch_id:
        clauses.append("batch_id=?")
        params.append(batch_id)
    if source_type:
        clauses.append("source_type=?")
        params.append(source_type)
    if journal:
        clauses.append("lower(journal) LIKE ?")
        params.append(f"%{journal.lower()}%")
    if review_status:
        clauses.append("review_status=?")
        params.append(review_status)
    for tag in evidence_tags or []:
        clauses.append("evidence_tags LIKE ?")
        params.append(f'%"{tag}"%')
    if antigen_class:
        clauses.append("lower(normalized_json) LIKE ?")
        params.append(f'%\"antigen_class\": \"{antigen_class.lower()}\"%')
    for tag in antigen_evidence_tags or []:
        clauses.append("lower(normalized_json) LIKE ?")
        params.append(f'%\"{str(tag).lower()}\"%')
    params.extend([max(1, limit), max(0, offset)])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM imported_records {where} ORDER BY created_at DESC, row_number LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        item["raw"] = json.loads(item.pop("raw_json") or "{}")
        item["normalized"] = json.loads(item.pop("normalized_json") or "{}")
        try:
            item["evidence_tags"] = json.loads(item.get("evidence_tags") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["evidence_tags"] = []
        try:
            item["validation_flags"] = json.loads(item.get("validation_flags") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["validation_flags"] = []
        result.append(item)
    return result

def review_import_record(record_id: str, status: str, reviewer: str = "", notes: str = "",
                         evidence_tags: list[str] | None = None,
                         antigen_class: str | None = None,
                         antigen_evidence_tags: list[str] | None = None) -> None:
    if status not in {"pending", "approved", "rejected", "needs_revision"}:
        raise ValueError("Invalid import record review status")
    conn = connect()
    row = conn.execute("SELECT batch_id,evidence_tags,normalized_json FROM imported_records WHERE record_id=?", (record_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown imported record: {record_id}")
    if evidence_tags is None:
        try:
            allowed_tags = json.loads(row["evidence_tags"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            allowed_tags = []
    else:
        allowed_tags = [tag for tag in evidence_tags if tag in EVIDENCE_TAGS]
    try:
        normalized = json.loads(row["normalized_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        normalized = {}
    if antigen_class is not None:
        normalized_class = _normalise_antigen_class(antigen_class)
        normalized["antigen_class"] = normalized_class if normalized_class in ANTIGEN_CLASSES else ""
    if antigen_evidence_tags is not None:
        normalized["antigen_evidence_tags"] = [tag for tag in antigen_evidence_tags if tag in ANTIGEN_EVIDENCE_TAGS]
    conn.execute(
        "UPDATE imported_records SET review_status=?,reviewer=?,review_notes=?,evidence_tags=?,normalized_json=?,reviewed_at=? WHERE record_id=?",
        (status, reviewer, notes, json.dumps(allowed_tags, ensure_ascii=False), json.dumps(normalized, ensure_ascii=False), utc_now(), record_id),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"import_review|{record_id}|{time.time_ns()}"), "import_record", record_id,
         "review_status", "", status, notes, "[]", "", reviewer or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()

def publish_import_record(record_id: str, actor: str = "gui_user", reason: str = "") -> str:
    """Publish one approved imported row to versioned observations."""
    conn = connect()
    row = conn.execute(
        "SELECT r.*,b.source_database AS batch_source_database,b.release,b.path,b.sha256 AS batch_sha256,b.source_type AS batch_source_type,b.journal AS batch_journal FROM imported_records r JOIN import_batches b ON b.batch_id=r.batch_id WHERE r.record_id=?",
        (record_id,),
    ).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown imported record: {record_id}")
    if row["review_status"] != "approved":
        conn.close()
        raise PermissionError("只有 approved 的导入行可以发布")
    normalized = json.loads(row["normalized_json"] or "{}")
    source_path = str(row["path"] or "")
    source_sha256 = ""
    source_row = conn.execute(
        "SELECT file_id,sha256 FROM source_files WHERE path=? OR sha256=? ORDER BY imported_at DESC LIMIT 1",
        (source_path, str(row["batch_sha256"] or "")),
    ).fetchone()
    source_file_id = str(source_row["file_id"] if source_row else stable_id("file", source_path))
    source_sha256 = str(source_row["sha256"] if source_row else row["batch_sha256"] or "")
    payload = {
        **normalized,
        "raw_file": source_path,
        "source_file_id": source_file_id,
        "source_sha256": source_sha256,
        "source_database": normalized.get("source_database") or row["source_database"] or row["batch_source_database"],
        "source_release": row["release"] or "",
        "source_type": row["source_type"] or row["batch_source_type"] or "database",
        "journal": row["journal"] or row["batch_journal"] or "",
        "evidence_tags": json.loads(row["evidence_tags"] or "[]"),
        "source_row_number": row["row_number"],
        "raw_values": json.loads(row["raw_json"] or "{}"),
    }
    observation_id = stable_id("observation", f"import|{record_id}")
    previous = conn.execute("SELECT version,payload_json FROM observations WHERE observation_id=?", (observation_id,)).fetchone()
    version = int(previous["version"]) + 1 if previous else 1
    conn.execute(
        "INSERT OR REPLACE INTO observations(observation_id,source_database,source_table_or_view,source_record_id,pair_key,source_file_id,source_sha256,source_release,source_row_number,payload_json,version,published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (observation_id, payload["source_database"], "imported_records", row["source_record_id"] or record_id,
         row["pair_key"], source_file_id, source_sha256, row["release"] or "", int(row["row_number"] or 0),
         json.dumps(payload, ensure_ascii=False), version, utc_now()),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"publish_import|{record_id}|{time.time_ns()}"), "observation", observation_id,
         "import_publish", json.dumps(json.loads(previous["payload_json"]) if previous else {}, ensure_ascii=False),
         json.dumps(payload, ensure_ascii=False), reason or "导入行审核后发布", "[]", "", actor, utc_now()),
    )
    conn.commit()
    conn.close()
    return observation_id

def request_plan_pause(plan_id: str) -> None:
    conn = connect()
    conn.execute(
        "UPDATE agent_plans SET pause_requested=1,updated_at=? WHERE plan_id=? AND status='executing'",
        (utc_now(), plan_id),
    )
    conn.commit()
    conn.close()

def resume_plan(plan_id: str) -> None:
    conn = connect()
    conn.execute(
        "UPDATE agent_plans SET pause_requested=0,cancel_requested=0,status='draft',error='',updated_at=? WHERE plan_id=? AND status IN ('paused','failed')",
        (utc_now(), plan_id),
    )
    conn.commit()
    conn.close()

def cancel_plan(plan_id: str) -> None:
    """Request cancellation at the next safe plan-step boundary."""
    conn = connect()
    row = conn.execute("SELECT status FROM agent_plans WHERE plan_id=?", (plan_id,)).fetchone()
    if row and str(row["status"] or "") == "executing":
        conn.execute(
            "UPDATE agent_plans SET cancel_requested=1,updated_at=? WHERE plan_id=?",
            (utc_now(), plan_id),
        )
    elif row and str(row["status"] or "") in {"draft", "paused", "failed"}:
        conn.execute(
            "UPDATE agent_plans SET cancel_requested=0,status='cancelled',error='用户取消计划',updated_at=? WHERE plan_id=?",
            (utc_now(), plan_id),
        )
    conn.commit()
    conn.close()

def list_execution_plans(limit: int = 50, statuses: list[str] | None = None) -> list[dict[str, Any]]:
    conn = connect()
    params: list[Any] = []
    where = ""
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        where = f"WHERE status IN ({placeholders})"
        params.extend(statuses)
    params.append(max(1, int(limit)))
    rows = conn.execute(f"SELECT * FROM agent_plans {where} ORDER BY updated_at DESC LIMIT ?", tuple(params)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def set_label_definition_active(label_id: str, active: bool, actor: str = "gui_user") -> None:
    conn = connect()
    row = conn.execute("SELECT active FROM label_definitions WHERE label_id=?", (str(label_id),)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown label definition: {label_id}")
    before = "启用" if bool(row["active"]) else "停用"
    after = "启用" if active else "停用"
    conn.execute("UPDATE label_definitions SET active=?,updated_at=? WHERE label_id=?", (int(bool(active)), utc_now(), str(label_id)))
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"label_active|{label_id}|{time.time_ns()}"), "label_definition", str(label_id),
         "active", before, after, "修改标签启用状态", "[]", "", actor or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()

def review_new_label_proposal(proposal_id: str, action: str, actor: str = "gui_user",
                              target_label_key: str = "") -> dict[str, Any]:
    """Accept a new label, merge it into an existing label, or reject it."""
    action_key = str(action or "").strip().lower()
    if action_key not in {"accept_new", "merge_existing", "reject"}:
        raise ValueError("标签候选操作必须是 accept_new、merge_existing 或 reject")
    conn = connect()
    row = conn.execute("SELECT * FROM label_proposals WHERE proposal_id=?", (str(proposal_id),)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"找不到标签候选：{proposal_id}")
    item = dict(row)
    try:
        evidence_ids = json.loads(item.get("evidence_ids_json") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        evidence_ids = []
    try:
        aliases = json.loads(item.get("aliases_json") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        aliases = []
    try:
        criteria = json.loads(item.get("criteria_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        criteria = {}
    if action_key != "reject":
        if not evidence_ids or not str(item.get("locator") or "").strip():
            conn.close()
            raise ValueError("新标签必须有 evidence_id 和原文定位后才能确认")
        locator_status = str(item.get("locator_status") or "missing").strip().lower()
        if locator_status not in {"fulltext", "supplement", "abstract", "metadata"}:
            conn.close()
            raise ValueError("新标签的证据定位必须是正文、补充材料、摘要或元数据")
        if action_key == "merge_existing" and not str(target_label_key or "").strip():
            conn.close()
            raise ValueError("请选择要并入的已有标签")
    conn.close()
    selected_key = str(target_label_key or item.get("proposed_key") or "").strip()
    definition = None
    if action_key == "accept_new":
        definition = save_label_definition(
            str(item.get("proposed_key") or selected_key), str(item.get("proposed_name") or selected_key),
            str(item.get("group_key") or "custom"), str(item.get("description") or ""),
            str(item.get("scope") or "both"), aliases=aliases, criteria=criteria, actor=actor,
        )
        selected_key = str(definition.get("label_key") or selected_key)
    elif action_key == "merge_existing":
        existing = list_label_definitions(active_only=False)
        match = next((value for value in existing if str(value.get("label_key")) == selected_key), None)
        if not match:
            raise KeyError(f"找不到要并入的标签：{selected_key}")
        aliases = list(match.get("aliases") or [])
        proposed_name = str(item.get("proposed_name") or "").strip()
        if proposed_name and proposed_name not in aliases and proposed_name != str(match.get("label_name") or ""):
            aliases.append(proposed_name)
        definition = save_label_definition(
            str(match.get("label_key")), str(match.get("label_name")), str(match.get("group_key") or "custom"),
            str(match.get("description") or ""), str(match.get("scope") or "both"), aliases=aliases,
            criteria=match.get("criteria") if isinstance(match.get("criteria"), dict) else {},
            label_id=str(match.get("label_id") or ""), actor=actor,
        )
    if action_key != "reject" and selected_key:
        try:
            locator_status = str(item.get("locator_status") or "fulltext")
            save_label_assignment(
                str(item.get("subject_type") or "paper"), str(item.get("subject_id") or ""), selected_key,
                source="human", ai_confidence=str(item.get("ai_confidence") or "weak"),
                evidence_strength=str(item.get("evidence_strength") or "unknown"), locator_status=locator_status,
                evidence_ids=evidence_ids, locator=str(item.get("locator") or ""), quote=str(item.get("quote") or ""),
                rationale=str(item.get("rationale") or "人工确认论文新标签"), uncertainty=str(item.get("uncertainty") or ""),
                review_status="confirmed_metadata" if locator_status == "metadata" else "confirmed", run_id=str(item.get("run_id") or ""), reviewer=actor,
            )
        except Exception as exc:
            raise ValueError(f"标签定义已保存，但当前论文标签赋值失败：{exc}") from exc
    new_status = "rejected" if action_key == "reject" else ("merged" if action_key == "merge_existing" else "accepted")
    conn = connect()
    conn.execute(
        "UPDATE label_proposals SET review_status=?,reviewer=?,reviewed_at=?,updated_at=? WHERE proposal_id=?",
        (new_status, actor or "gui_user", utc_now(), utc_now(), str(proposal_id)),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"label_proposal|{proposal_id}|{time.time_ns()}"), "label_proposal", str(proposal_id),
         "review_status", "suggested", new_status, f"人工处理新标签候选：{action_key}",
         json.dumps(evidence_ids, ensure_ascii=False), str(item.get("run_id") or ""), actor or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()
    return {"proposal_id": str(proposal_id), "status": new_status, "label_key": selected_key, "definition": definition or {}}

def count_evidence(study_id: str = "") -> int:
    """Return the number of saved evidence items for a paper.

    The desktop page displays evidence in bounded pages so a long paper cannot
    freeze the Qt table or silently stop at the first 500 rows.
    """
    conn = connect()
    if study_id:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM evidence_items WHERE study_id=?",
            (study_id,),
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) AS count FROM evidence_items").fetchone()
    conn.close()
    return int(row["count"] or 0) if row is not None else 0

def list_evidence(study_id: str = "", limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
    """List a bounded evidence page.

    ``offset`` is optional for compatibility with existing callers.  The
    evidence table is intentionally paged rather than loading an unbounded
    number of page chunks into a QTableWidget at once.
    """
    page_limit = max(1, min(int(limit or 500), 5000))
    page_offset = max(0, int(offset or 0))
    conn = connect()
    if study_id:
        rows = conn.execute(
            "SELECT * FROM evidence_items WHERE study_id=? ORDER BY retrieved_at DESC LIMIT ? OFFSET ?",
            (study_id, page_limit, page_offset),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM evidence_items ORDER BY retrieved_at DESC LIMIT ? OFFSET ?",
            (page_limit, page_offset),
        ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["evidence_tags"] = json.loads(item.get("evidence_tags") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["evidence_tags"] = []
        result.append(item)
    return result

def list_proposals(entity_id: str = "", limit: int = 500) -> list[dict[str, Any]]:
    conn = connect()
    if entity_id:
        rows = conn.execute(
            "SELECT * FROM field_proposals WHERE entity_id=? ORDER BY created_at DESC LIMIT ?",
            (entity_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM field_proposals ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def list_proposals_for_study(study_id: str = "", limit: int = 500) -> list[dict[str, Any]]:
    """List field proposals belonging to extraction runs for one paper.

    ``field_proposals`` stores the normalized entity key, while the paper
    page selects by ``study_id``.  Joining through ``agent_runs.input_scope``
    keeps the UI query scoped to the selected paper without weakening the
    audit schema or mixing proposals from another study.
    """
    study_key = str(study_id or "").strip()
    if not study_key:
        return []
    conn = connect()
    rows = conn.execute(
        "SELECT fp.* FROM field_proposals fp "
        "JOIN agent_runs ar ON ar.run_id=fp.run_id "
        "WHERE ar.input_scope=? ORDER BY fp.created_at DESC LIMIT ?",
        (study_key, max(1, int(limit or 500))),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_latest_document_run(study_id: str = "") -> dict[str, Any]:
    """Return the latest persisted single-paper extraction result for a study.

    The paper page can be reopened after the worker has exited. Reading the
    saved run snapshot keeps the result overview honest instead of resetting a
    completed zero-result run to the generic "not started" message.
    """
    study_key = str(study_id or "").strip()
    if not study_key:
        return {}
    conn = connect()
    row = conn.execute(
        "SELECT run_id,status,error,output_json,started_at,finished_at "
        "FROM agent_runs WHERE task_type='extract_candidate_fields' AND input_scope=? "
        "ORDER BY started_at DESC LIMIT 1",
        (study_key,),
    ).fetchone()
    conn.close()
    if not row:
        return {}
    result: dict[str, Any] = {
        "run_id": str(row["run_id"] or ""),
        "status": str(row["status"] or ""),
        "error": str(row["error"] or ""),
        "started_at": str(row["started_at"] or ""),
        "finished_at": str(row["finished_at"] or ""),
    }
    try:
        payload = json.loads(row["output_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    if isinstance(payload, dict):
        result.update(payload)
    result["run_id"] = str(result.get("run_id") or row["run_id"] or "")
    result["status"] = str(result.get("status") or row["status"] or "")
    if row["error"] and not result.get("error"):
        result["error"] = str(row["error"])
    return result

def get_peptide_origin_classifier_status() -> dict[str, Any]:
    from peptide_classifier import classifier_status

    conn = connect()
    try:
        examples, diagnostics = _peptide_origin_training_examples(conn)
        model = classifier_status(_peptide_origin_classifier_artifact_dir())
        return {
            "model": model,
            "readiness": diagnostics.get("readiness") or {},
            "diagnostics": diagnostics,
            "artifact_dir": str(_peptide_origin_classifier_artifact_dir()),
        }
    finally:
        conn.close()

def train_peptide_origin_classifier() -> dict[str, Any]:
    """Train from evidence-backed Agent labels plus unlabeled Agent context."""
    from peptide_classifier import train_classifier

    conn = connect()
    try:
        examples, diagnostics = _peptide_origin_training_examples(conn)
        result = train_classifier(examples, _peptide_origin_classifier_artifact_dir())
        result["diagnostics"] = diagnostics
        if result.get("status") != "trained":
            return result
        result["suggestions"] = _refresh_unconfirmed_peptide_classifier_suggestions(conn)
        conn.commit()
        return result
    finally:
        conn.close()

def list_candidate_observations(review_status: str = "", study_id: str = "", limit: int = 500,
                                include_superseded: bool = False) -> list[dict[str, Any]]:
    """Review queue: only the effective (active) extraction result per paper."""
    conn = connect()
    clauses: list[str] = []
    params: list[Any] = []
    if not include_superseded:
        clauses.append(ACTIVE_RECORD_SQL)
    if review_status:
        clauses.append("review_status=?")
        params.append(review_status)
    if study_id:
        clauses.append("study_id=?")
        params.append(study_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, limit))
    rows = conn.execute(
        f"SELECT * FROM candidate_observations {where} ORDER BY created_at DESC LIMIT ?", tuple(params)
    ).fetchall()
    conn.close()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["payload"] = {}
        item["extraction_status"] = _normalise_extraction_status(
            item.get("extraction_status"), "incomplete",
        )
        item["payload"]["extraction_status"] = item["extraction_status"]
        item["classification_status"] = _normalise_classification_status(
            item.get("classification_status") or item["payload"].get("classification_status"),
            "unresolved",
        )
        item["payload"]["classification_status"] = item["classification_status"]
        if str(item.get("data_profile") or "") == "peptide_observation":
            source_status = str(item["payload"].get("source_status") or "").strip().lower()
            if source_status not in {"confirmed", "undetermined"}:
                source_status = "confirmed" if str(item["payload"].get("source_gene") or "").strip() else "undetermined"
            item["source_status"] = source_status
            item["source_status_zh"] = "来源已确定" if source_status == "confirmed" else "来源未确定"
            item["payload"]["source_status"] = source_status
            item["payload"]["source_status_zh"] = item["source_status_zh"]
        try:
            item["evidence_ids"] = json.loads(item.get("evidence_ids") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["evidence_ids"] = []
        result.append(item)
    return result

def list_mutation_mapping_observations(
    source: str = "candidate", limit: int = 5000,
) -> list[dict[str, Any]]:
    """Return the per-peptide mutation->peptide mapping cohort only.

    ``source="candidate"`` reads candidate_observations (the review queue),
    ``source="formal"`` reads published observations.  Origin-composition
    statistics should still use the full observation set; this function is
    strictly for analyses that assert a per-peptide mutation correspondence.
    """
    table = "observations" if source == "formal" else "candidate_observations"
    active_clause = "" if source == "formal" else f"AND {ACTIVE_RECORD_SQL} "
    conn = connect()
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE {MUTATION_MAPPING_SQL_WHERE} {active_clause}"
        "ORDER BY rowid DESC LIMIT ?",
        (max(1, limit),),
    ).fetchall()
    conn.close()
    result: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        try:
            row["payload"] = json.loads(row.pop("payload_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            row["payload"] = {}
        if mutation_mapping_exclusion(row) != "eligible":
            continue
        triad = _mutation_mapping_triad_of(row)
        result.append({
            "source": source,
            "observation_id": row.get("candidate_id") or row.get("observation_id") or "",
            "study_id": row.get("study_id") or "",
            "peptide": row["payload"].get("peptide_sequence") or row["payload"].get("peptide") or "",
            "provisional_class": row.get("provisional_class") or row["payload"].get("provisional_class"),
            "mutation": row["payload"].get("mutation") or "",
            "mutation_evidence_scope": _mutation_mapping_scope_of(row),
            "mutation_evidence_ids": triad["mutation_evidence_ids"],
            "mutation_locator": triad["mutation_locator"],
            "mutation_quote": triad["mutation_quote"],
            "mutation_rationale": str(row.get("mutation_rationale") or row["payload"].get("mutation_rationale") or ""),
        })
    return result

def mutation_mapping_funnel() -> dict[str, Any]:
    """Evidence funnel for the per-peptide mutation->peptide cohort.

    Reports, for each table, how many observations are excluded and why, so
    ``group_level`` records can never silently inflate a mapping count.
    """
    conn = connect()
    breakdown: dict[str, Any] = {}
    for label, table in (("candidate_observations", "candidate_observations"),
                         ("observations", "observations")):
        where = f"WHERE {ACTIVE_RECORD_SQL}" if table == "candidate_observations" else ""
        rows = conn.execute(f"SELECT * FROM {table} {where}").fetchall()
        counts = {key: 0 for key in MUTATION_MAPPING_EXCLUSIONS}
        for raw in rows:
            row = dict(raw)
            try:
                row["payload"] = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                row["payload"] = {}
            counts[mutation_mapping_exclusion(row)] += 1
        breakdown[label] = {
            "total": len(rows),
            "eligible": counts["eligible"],
            "excluded": len(rows) - counts["eligible"],
            "by_exclusion": counts,
            "exclusion_labels": MUTATION_MAPPING_EXCLUSIONS,
        }
    conn.close()
    return {
        "allowed_scopes": sorted(MUTATION_MAPPING_ALLOWED_SCOPES),
        "sql_where": MUTATION_MAPPING_SQL_WHERE,
        "tables": breakdown,
        "eligible_total": sum(item["eligible"] for item in breakdown.values()),
        "excluded_total": sum(item["excluded"] for item in breakdown.values()),
    }

def record_extraction_attempt(candidate_id: str, study_id: str = "", run_id: str = "",
                              status: str = "failed", observation_count: int = 0,
                              model: str = "", prompt_version: str = "") -> str:
    """Persist one attempt so a paper is never silently re-queued forever.

    ``no_observation`` is terminal: the paper was processed and simply
    reported no peptide, which is different from a failed run (retryable).
    """
    conn = connect()
    try:
        key = str(run_id or "").strip() or f"{candidate_id}|{utc_now()}"
        attempt_id = stable_id("extraction_attempt", key)
        conn.execute(
            "INSERT OR REPLACE INTO literature_extraction_attempts "
            "(attempt_id,candidate_id,study_id,run_id,status,observation_count,model,prompt_version,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (attempt_id, str(candidate_id or ""), str(study_id or ""), str(run_id or ""),
             str(status or "failed"), int(observation_count or 0), str(model or ""),
             str(prompt_version or ""), utc_now()),
        )
        conn.commit()
    finally:
        conn.close()
    return attempt_id

def latest_extraction_attempt(candidate_id: str) -> dict[str, Any] | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM literature_extraction_attempts WHERE candidate_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (str(candidate_id or ""),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()

def supersede_study_observations(study_id: str, keep_run_id: str = "",
                                 protect_published: bool = True) -> dict[str, Any]:
    """Replace the effective result of one paper with a newer run.

    Only marks rows; nothing is deleted.  Published rows stay active so a
    human decision is never silently discarded -- they are returned in the
    report for explicit migration.
    """
    conn = connect()
    try:
        report = _supersede_study_observations(conn, study_id, keep_run_id, protect_published)
        conn.commit()
    finally:
        conn.close()
    return report

def restore_archived_observations(candidate_ids: list[str], study_id: str = "") -> int:
    """Undo a specific archival when a rerun failed and must not lose old data.

    ``study_id`` matters when the failed run already staged a few rows: those
    rows must be archived as part of the rollback, otherwise one paper ends up
    with two effective runs again.
    """
    ids = [str(value) for value in (candidate_ids or []) if str(value).strip()]
    if not ids:
        return 0
    conn = connect()
    try:
        placeholders = ",".join("?" for _ in ids)
        cur = conn.execute(
            "UPDATE candidate_observations SET record_status=? "
            f"WHERE candidate_id IN ({placeholders}) AND record_status=?",
            (ACTIVE_RECORD_STATUS, *ids, SUPERSEDED_RECORD_STATUS),
        )
        restored = int(cur.rowcount or 0)
        if str(study_id or "").strip():
            conn.execute(
                "UPDATE candidate_observations SET record_status=? "
                f"WHERE study_id=? AND {ACTIVE_RECORD_SQL} "
                f"AND candidate_id NOT IN ({placeholders}) "
                "AND COALESCE(review_status,'')<>'published'",
                (SUPERSEDED_RECORD_STATUS, str(study_id), *ids),
            )
        conn.commit()
        return restored
    finally:
        conn.close()

def mark_candidate_extraction_status(candidate_id: str, status: str) -> None:
    """Write the queue state back so build_extraction_queue can converge."""
    conn = connect()
    try:
        conn.execute(
            "UPDATE literature_candidates SET extraction_status=? WHERE candidate_id=?",
            (str(status or "pending"), str(candidate_id or "")),
        )
        conn.commit()
    finally:
        conn.close()

def list_candidate_field_proposals(candidate_id: str, limit: int = 500) -> list[dict[str, Any]]:
    """Return the field evidence attached to one paper observation.

    Field proposals remain a normalized, auditable storage layer, but the
    user reviews them as part of the parent candidate observation.  The
    candidate's run and stable entity id are used together so fields from a
    different extraction run cannot appear in the observation detail.
    """
    conn = connect()
    candidate = conn.execute(
        "SELECT run_id, payload_json FROM candidate_observations WHERE candidate_id=?",
        (str(candidate_id or ""),),
    ).fetchone()
    if not candidate:
        conn.close()
        return []
    try:
        payload = json.loads(candidate["payload_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    entity_id = str(payload.get("entity_id") or "").strip()
    if entity_id:
        rows = conn.execute(
            "SELECT * FROM field_proposals WHERE run_id=? AND entity_id=? "
            "ORDER BY created_at, field_name LIMIT ?",
            (candidate["run_id"], entity_id, max(1, int(limit))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM field_proposals WHERE run_id=? ORDER BY created_at, field_name LIMIT ?",
            (candidate["run_id"], max(1, int(limit))),
        ).fetchall()
    conn.close()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        for key in ("original_value", "proposed_value", "evidence_ids"):
            value = item.get(key)
            if key == "evidence_ids":
                try:
                    item[key] = json.loads(value or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    item[key] = []
            else:
                try:
                    item[key] = json.loads(value) if value is not None else None
                except (TypeError, ValueError, json.JSONDecodeError):
                    item[key] = value
        result.append(item)
    return result

def review_candidate_observation(candidate_id: str, status: str, reviewer: str = "", notes: str = "") -> None:
    if status not in {"pending", "approved", "rejected", "needs_revision"}:
        raise ValueError("Invalid candidate observation review status")
    conn = connect()
    row = conn.execute("SELECT * FROM candidate_observations WHERE candidate_id=?", (candidate_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown candidate observation: {candidate_id}")
    if str(row["record_status"] or ACTIVE_RECORD_STATUS).strip().lower() == SUPERSEDED_RECORD_STATUS:
        conn.close()
        raise PermissionError("该观察已被新版抽取替换（superseded），请审核当前生效记录")
    # Published observations are immutable through the review queue.  They
    # remain visible in the history filter, but must not re-enter the
    # confirmation workflow or make the pending count misleading.
    if str(row["review_status"] or "") == "published":
        conn.close()
        raise PermissionError("已发布观察不能再次确认；如需更正，请通过审计记录创建修订")
    if status == "approved" and _normalise_extraction_status(row["extraction_status"], "incomplete") != "completed":
        conn.close()
        raise PermissionError("抽取未完成的观察不能确认；请先完成肽字段抽取")
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    classification_before = _classification_fields(payload)
    if str(row["data_profile"] or "") == "peptide_observation" or classification_before.get("provisional_class"):
        if status == "approved":
            if not classification_before.get("provisional_class"):
                raise PermissionError("该肽观察缺少候选主分类，无法确认；请先标记为 unclassified 或补充分类证据")
            if not classification_before.get("classification_evidence_ids"):
                try:
                    row_evidence = json.loads(row["evidence_ids"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    row_evidence = []
                classification_before["classification_evidence_ids"] = [str(value) for value in row_evidence if str(value).strip()]
            if not classification_before.get("classification_evidence_ids") or not classification_before.get("classification_locator"):
                raise PermissionError("肽来源分类必须包含 evidence_id 和原文定位后才能确认")
            classification_before["confirmed_class"] = classification_before["provisional_class"]
            classification_before["classification_status"] = (
                "unresolved" if classification_before["provisional_class"] == "unclassified" else "approved"
            )
        elif status == "rejected":
            classification_before["classification_status"] = "rejected"
        elif status == "needs_revision":
            classification_before["classification_status"] = (
                "unresolved" if classification_before.get("provisional_class") in {"", "unclassified"}
                else "pending"
            )
        payload.update(classification_before)
        conn.execute(
            "UPDATE candidate_observations SET payload_json=?,provisional_class=?,confirmed_class=?,classification_status=?,"
            "classification_basis=?,classification_confidence=?,classification_evidence_ids=?,classification_locator=?,"
            "classification_quote=?,classification_rationale=?,original_origin_text=?,classification_version=? WHERE candidate_id=?",
            (json.dumps(payload, ensure_ascii=False), classification_before.get("provisional_class"),
             classification_before.get("confirmed_class"), classification_before.get("classification_status"),
             classification_before.get("classification_basis"), classification_before.get("classification_confidence"),
             json.dumps(classification_before.get("classification_evidence_ids") or [], ensure_ascii=False),
             classification_before.get("classification_locator"), classification_before.get("classification_quote"),
             classification_before.get("classification_rationale"), classification_before.get("original_origin_text"),
             classification_before.get("classification_version"), candidate_id),
        )
    conn.execute(
        "UPDATE candidate_observations SET review_status=?,reviewer=?,review_notes=?,reviewed_at=? WHERE candidate_id=?",
        (status, reviewer, notes, utc_now(), candidate_id),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"candidate_observation_review|{candidate_id}|{time.time_ns()}"),
         "candidate_observation", candidate_id, "review_status", row["review_status"], status,
         notes, row["evidence_ids"], row["run_id"], reviewer or "gui_user", utc_now()),
    )
    # A paper observation is the single review unit.  Keep the normalized
    # field rows synchronized for audit/export, but do not require a second
    # field-by-field confirmation step in the GUI.
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    entity_id = str(payload.get("entity_id") or "").strip()
    if entity_id:
        linked = conn.execute(
            "SELECT proposal_id,entity_id,field_name,original_value,proposed_value,evidence_ids,status "
            "FROM field_proposals WHERE run_id=? AND entity_id=?",
            (row["run_id"], entity_id),
        ).fetchall()
        proposal_status = "approved" if status == "approved" else "candidate"
        for proposal in linked:
            previous = str(proposal["status"] or "candidate")
            if previous == "published":
                continue
            conn.execute(
                "UPDATE field_proposals SET status=? WHERE proposal_id=?",
                (proposal_status, proposal["proposal_id"]),
            )
            if previous != proposal_status:
                conn.execute(
                    "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (stable_id("audit", f"proposal_observation_review|{proposal['proposal_id']}|{time.time_ns()}"),
                     "proposal", proposal["entity_id"], proposal["field_name"],
                     proposal["original_value"] or "", proposal["proposed_value"] or "",
                     notes or "随论文观察一并审核", proposal["evidence_ids"] or "[]",
                     row["run_id"] or "", reviewer or "gui_user", utc_now()),
                )
    conn.commit()
    conn.close()

def review_candidate_classification(candidate_id: str, confirmed_class: str,
                                    actor: str = "gui_user", reason: str = "") -> dict[str, Any]:
    """Set the human-confirmed primary class while preserving the AI proposal."""
    classification = _normalise_peptide_classification(confirmed_class)
    if classification not in PEPTIDE_CLASSIFICATION_CLASSES:
        raise ValueError("confirmed_class 必须是受控的五类或 unclassified")
    conn = connect()
    row = conn.execute(
        "SELECT * FROM candidate_observations WHERE candidate_id=?",
        (candidate_id,),
    ).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown candidate observation: {candidate_id}")
    if str(row["record_status"] or ACTIVE_RECORD_STATUS).strip().lower() == SUPERSEDED_RECORD_STATUS:
        conn.close()
        raise PermissionError("该观察已被新版抽取替换（superseded），请确认当前生效记录")
    if str(row["data_profile"] or "") == "peptide_observation" and _normalise_extraction_status(
        row["extraction_status"], "incomplete",
    ) != "completed":
        conn.close()
        raise PermissionError("抽取未完成的肽观察不能发布")
    if str(row["review_status"] or "") == "published":
        conn.close()
        raise PermissionError("已发布观察不能直接修改分类，请通过审计修订")
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    before = _classification_fields(payload)
    evidence_for_class = before.get("classification_evidence_ids") or []
    if not evidence_for_class:
        try:
            evidence_for_class = json.loads(row["evidence_ids"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            evidence_for_class = []
    if not evidence_for_class or not str(before.get("classification_locator") or "").strip():
        conn.close()
        raise PermissionError("正式分类必须关联 evidence_id 和原文定位")
    before["classification_evidence_ids"] = [str(value) for value in evidence_for_class if str(value).strip()]
    classification_status = "unresolved" if classification == "unclassified" else "approved"
    payload.update({
        **before,
        "confirmed_class": classification,
        "classification_status": classification_status,
        "classification_parent": PEPTIDE_CLASSIFICATION_PARENTS.get(classification, "unclassified"),
        "classification_version": PEPTIDE_CLASSIFICATION_VERSION,
    })
    conn.execute(
        "UPDATE candidate_observations SET payload_json=?,provisional_class=?,confirmed_class=?,classification_status=?,"
        "classification_basis=?,classification_confidence=?,classification_evidence_ids=?,classification_locator=?,"
        "classification_quote=?,classification_rationale=?,original_origin_text=?,classification_version=?,"
        "review_notes=COALESCE(review_notes,'') || ?,reviewed_at=? WHERE candidate_id=?",
        (json.dumps(payload, ensure_ascii=False), payload.get("provisional_class"), payload.get("confirmed_class"),
         payload.get("classification_status"), payload.get("classification_basis"), payload.get("classification_confidence"),
         json.dumps(payload.get("classification_evidence_ids") or [], ensure_ascii=False), payload.get("classification_locator"),
         payload.get("classification_quote"), payload.get("classification_rationale"), payload.get("original_origin_text"),
         payload.get("classification_version"), ("\n" + reason if reason else ""), utc_now(), candidate_id),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"classification|{candidate_id}|{time.time_ns()}"),
         "candidate_observation", candidate_id, "confirmed_class",
         before.get("confirmed_class", ""), classification, reason or "人工确认肽来源分类",
         json.dumps(before.get("classification_evidence_ids") or json.loads(row["evidence_ids"] or "[]"), ensure_ascii=False),
         row["run_id"] or "", actor, utc_now()),
    )
    conn.commit()
    conn.close()
    return {"candidate_id": candidate_id, "payload": payload, "classification_status": classification_status}

def approve_candidate(proposal_id: str, actor: str, note: str = "") -> None:
    conn = connect()
    row = conn.execute("SELECT * FROM field_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    if not row:
        raise KeyError(f"Unknown proposal: {proposal_id}")
    conn.execute("UPDATE field_proposals SET status=? WHERE proposal_id=?", ("approved", proposal_id))
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"approve|{proposal_id}|{time.time_ns()}"), "proposal", row["entity_id"],
         row["field_name"], row["original_value"], row["proposed_value"], note,
         row["evidence_ids"], row["run_id"], actor, utc_now()),
    )
    conn.commit()
    conn.close()

def publish_candidate(proposal_id: str, actor: str, reason: str = "") -> list[str]:
    """Publish one reviewed field proposal with an audit record."""
    conn = connect()
    row = conn.execute("SELECT * FROM field_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    conn.close()
    if not row:
        raise KeyError(f"Unknown proposal: {proposal_id}")
    if row["status"] != "approved":
        raise PermissionError("论文字段提案必须先经过人工确认（approved）后才能发布")
    try:
        proposed_value = json.loads(row["proposed_value"])
    except (TypeError, ValueError, json.JSONDecodeError):
        proposed_value = row["proposed_value"]
    published = publish_proposals(
        row["run_id"],
        [{
            "proposal_id": proposal_id,
            "entity_type": row["entity_type"] or "observation",
            "entity_id": row["entity_id"],
            "field_name": row["field_name"],
            "proposed_value": proposed_value,
            "evidence_ids": json.loads(row["evidence_ids"] or "[]"),
        }],
        actor,
        reason or "GUI 人工发布候选字段",
    )
    conn = connect()
    conn.execute("UPDATE field_proposals SET status=? WHERE proposal_id=?", ("published", proposal_id))
    conn.commit()
    conn.close()
    return published

def list_score_components(limit: int = 500) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute("SELECT * FROM score_components ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def list_audit_log(limit: int = 500) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute("SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def approve_score(entity_id: str, actor: str = "gui_user", note: str = "") -> None:
    """Mark a candidate truth score as human approved before publication."""
    conn = connect()
    row = conn.execute("SELECT * FROM score_components WHERE entity_id=?", (entity_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown score candidate: {entity_id}")
    if row["review_status"] == "published":
        conn.close()
        raise ValueError("已发布的评分不能再次确认")
    previous = str(row["review_status"] or "candidate")
    conn.execute(
        "UPDATE score_components SET review_status=?,truth_score_status=?,reviewer=?,updated_at=? WHERE entity_id=?",
        ("approved", "approved", actor or "gui_user", utc_now(), entity_id),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"score_approve|{entity_id}|{time.time_ns()}"),
         "score", entity_id, "review_status", previous, "approved", note or "真实性评分人工确认",
         row["evidence_ids"] or "[]", row["run_id"] or "", actor or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()

def approve_all_pending_reviews(actor: str = "gui_user",
                                note: str = "发布与审计页面全部确认") -> dict[str, int]:
    """Approve pending paper observations and scores in one audited transaction.

    Field rows linked to a paper observation are synchronized as part of that
    observation; they are not treated as an independent review queue. This
    operation only changes review states and never publishes formal data.
    """
    reviewer = str(actor or "gui_user")
    reason = str(note or "发布与审计页面全部确认")
    now = utc_now()
    conn = connect()
    counts = {"candidate_observations": 0, "proposals": 0, "scores": 0, "total": 0}
    try:
        candidate_rows = conn.execute(
            "SELECT candidate_id,review_status,data_profile,extraction_status,evidence_ids,run_id,payload_json,"
            "provisional_class,confirmed_class,classification_status,classification_basis,"
            "classification_confidence,classification_evidence_ids,classification_locator,"
            "classification_quote,classification_rationale,original_origin_text,classification_version "
            "FROM candidate_observations WHERE review_status='pending'"
        ).fetchall()
        for row in candidate_rows:
            if str(row["data_profile"] or "") == "peptide_observation" and _normalise_extraction_status(
                row["extraction_status"], "incomplete",
            ) != "completed":
                continue
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            classification_keys_present = any(
                key in payload for key in ("provisional_class", "confirmed_class", "classification_status", "classification_version")
            ) or str(row["data_profile"] or "") == "peptide_observation"
            if classification_keys_present:
                # Older candidates may have classification values only in the
                # normalized columns.  Rehydrate those values before applying
                # the same evidence and confirmation gates as new candidates.
                for field_name in (
                    "provisional_class", "confirmed_class", "classification_status",
                    "classification_basis", "classification_confidence",
                    "classification_evidence_ids", "classification_locator",
                    "classification_quote", "classification_rationale",
                    "original_origin_text", "classification_version",
                ):
                    if field_name not in payload and row[field_name] not in (None, "", "[]"):
                        value = row[field_name]
                        if field_name == "classification_evidence_ids":
                            try:
                                value = json.loads(value or "[]")
                            except (TypeError, ValueError, json.JSONDecodeError):
                                value = []
                        payload[field_name] = value
                classification = _classification_fields(payload)
                if not classification.get("provisional_class"):
                    # Bulk approval must never invent a classification. Leave
                    # this item pending for a targeted human decision.
                    continue
                if not classification.get("classification_evidence_ids"):
                    try:
                        row_evidence = json.loads(row["evidence_ids"] or "[]")
                    except (TypeError, ValueError, json.JSONDecodeError):
                        row_evidence = []
                    classification["classification_evidence_ids"] = [
                        str(value) for value in row_evidence if str(value).strip()
                    ]
                # Keep bulk approval subject to the same evidence gate as a
                # targeted peptide review.  Items without a usable locator
                # remain pending for an explicit correction.
                if (not classification.get("classification_evidence_ids")
                        or not classification.get("classification_locator")):
                    continue
                classification["confirmed_class"] = classification["provisional_class"]
                classification["classification_status"] = (
                    "unresolved" if classification["provisional_class"] == "unclassified" else "approved"
                )
                payload.update(classification)
                conn.execute(
                    "UPDATE candidate_observations SET payload_json=?,provisional_class=?,confirmed_class=?,"
                    "classification_status=?,classification_basis=?,classification_confidence=?,"
                    "classification_evidence_ids=?,classification_locator=?,classification_quote=?,"
                    "classification_rationale=?,original_origin_text=?,classification_version=? "
                    "WHERE candidate_id=?",
                    (json.dumps(payload, ensure_ascii=False), classification.get("provisional_class"),
                     classification.get("confirmed_class"), classification.get("classification_status"),
                     classification.get("classification_basis"), classification.get("classification_confidence"),
                     json.dumps(classification.get("classification_evidence_ids") or [], ensure_ascii=False),
                     classification.get("classification_locator"), classification.get("classification_quote"),
                     classification.get("classification_rationale"), classification.get("original_origin_text"),
                     classification.get("classification_version"), row["candidate_id"]),
                )
            conn.execute(
                "UPDATE candidate_observations SET review_status='approved',reviewer=?,"
                "review_notes=?,reviewed_at=? WHERE candidate_id=?",
                (reviewer, reason, now, row["candidate_id"]),
            )
            conn.execute(
                "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (stable_id("audit", f"candidate_observation_bulk_approve|{row['candidate_id']}|{time.time_ns()}"),
                 "candidate_observation", row["candidate_id"], "review_status",
                 "pending", "approved", reason, row["evidence_ids"] or "[]",
                 row["run_id"] or "", reviewer, now),
            )
            counts["candidate_observations"] += 1
            entity_id = str(payload.get("entity_id") or "").strip()
            if entity_id:
                proposal_rows = conn.execute(
                    "SELECT proposal_id,entity_id,field_name,original_value,proposed_value,"
                    "evidence_ids,run_id,status FROM field_proposals "
                    "WHERE run_id=? AND entity_id=? AND status IN ('candidate','pending')",
                    (row["run_id"], entity_id),
                ).fetchall()
                for proposal in proposal_rows:
                    conn.execute(
                        "UPDATE field_proposals SET status='approved' WHERE proposal_id=?",
                        (proposal["proposal_id"],),
                    )
                    conn.execute(
                        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (stable_id("audit", f"proposal_bulk_observation_approve|{proposal['proposal_id']}|{time.time_ns()}"),
                         "proposal", proposal["entity_id"], proposal["field_name"],
                         proposal["original_value"] or "", proposal["proposed_value"] or "", reason,
                         proposal["evidence_ids"] or "[]", proposal["run_id"] or "", reviewer, now),
                    )
                    counts["proposals"] += 1

        score_rows = conn.execute(
            "SELECT entity_id,review_status,evidence_ids,run_id FROM score_components "
            "WHERE review_status IN ('candidate','pending')"
        ).fetchall()
        for row in score_rows:
            conn.execute(
                "UPDATE score_components SET review_status='approved',reviewer=?,updated_at=? "
                "WHERE entity_id=?",
                (reviewer, now, row["entity_id"]),
            )
            conn.execute(
                "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (stable_id("audit", f"score_bulk_approve|{row['entity_id']}|{time.time_ns()}"),
                 "score", row["entity_id"], "review_status", row["review_status"] or "candidate",
                 "approved", reason, row["evidence_ids"] or "[]", row["run_id"] or "",
                 reviewer, now),
            )
            counts["scores"] += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    counts["total"] = sum(counts[key] for key in ("candidate_observations", "proposals", "scores"))
    return counts

def publish_all_approved_reviews(actor: str = "gui_user",
                                 reason: str = "发布与审计页面全部发布") -> dict[str, Any]:
    """Publish every currently approved review item.

    This is the batch counterpart to the three individual publish actions on
    the publication page.  It never changes pending review items to approved;
    only records that have already passed human review are considered.  Each
    item is published through the existing evidence checks and audit path, so
    an invalid item is reported without preventing other approved items from
    being published.
    """
    reviewer = str(actor or "gui_user")
    publish_reason = str(reason or "发布与审计页面全部发布")
    conn = connect()
    try:
        candidate_rows = conn.execute(
            "SELECT candidate_id,run_id,payload_json FROM candidate_observations "
            "WHERE review_status='approved' ORDER BY created_at"
        ).fetchall()
        score_ids = [str(row["entity_id"]) for row in conn.execute(
            "SELECT entity_id FROM score_components "
            "WHERE review_status='approved' ORDER BY updated_at"
        ).fetchall()]
    finally:
        conn.close()

    counts = {"candidate_observations": 0, "proposals": 0, "scores": 0, "total": 0}
    failures: list[dict[str, str]] = []

    for candidate in candidate_rows:
        candidate_id = str(candidate["candidate_id"])
        try:
            try:
                payload = json.loads(candidate["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            entity_id = str(payload.get("entity_id") or "").strip()
            if entity_id:
                conn = connect()
                linked_count = int(conn.execute(
                    "SELECT COUNT(*) FROM field_proposals WHERE run_id=? AND entity_id=? "
                    "AND status!='published'",
                    (candidate["run_id"], entity_id),
                ).fetchone()[0])
                conn.close()
            else:
                linked_count = 0
            publish_candidate_observation(candidate_id, reviewer, publish_reason)
            counts["candidate_observations"] += 1
            counts["proposals"] += linked_count
        except Exception as exc:
            failures.append({"entity_type": "candidate_observation", "entity_id": candidate_id,
                             "error": str(exc)})

    for entity_id in score_ids:
        try:
            conn = connect()
            row = conn.execute("SELECT * FROM score_components WHERE entity_id=?", (entity_id,)).fetchone()
            conn.close()
            if not row:
                raise KeyError(f"Unknown score candidate: {entity_id}")
            scores = {field: int(row[field] or 0) for field in SCORE_FIELDS}
            try:
                evidence_ids = json.loads(row["evidence_ids"] or "[]")
            except (TypeError, ValueError, json.JSONDecodeError):
                evidence_ids = []
            publish_score(entity_id, scores, reviewer, publish_reason, evidence_ids,
                          row["run_id"] or "", "direct_write")
            counts["scores"] += 1
        except Exception as exc:
            failures.append({"entity_type": "score", "entity_id": entity_id,
                             "error": str(exc)})

    counts["total"] = sum(counts[key] for key in ("candidate_observations", "proposals", "scores"))
    return {
        **counts,
        "attempted": len(candidate_rows) + len(score_ids),
        "failed": len(failures),
        "failures": failures,
    }

def save_review(action_type: str, group_id: str, status: str,
                reviewer: str = "", notes: str = "") -> None:
    """Persist a human review action for a pair, conflict, or overlap group."""
    if not action_type.strip() or not group_id.strip():
        raise ValueError("Review action_type and group_id are required")
    conn = connect()
    conn.execute(
        """INSERT INTO review_actions(action_type,group_id,status,reviewer,notes,updated_at)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(action_type, group_id) DO UPDATE SET
            status=excluded.status, reviewer=excluded.reviewer,
            notes=excluded.notes, updated_at=excluded.updated_at""",
        (action_type, group_id, status, reviewer, notes, utc_now()),
    )
    conn.commit()
    conn.close()

def get_review_status(action_type: str, group_id: str) -> dict[str, str]:
    conn = connect()
    row = conn.execute(
        "SELECT action_type,group_id,status,reviewer,notes,updated_at FROM review_actions WHERE action_type=? AND group_id=?",
        (action_type, group_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else {
        "action_type": action_type,
        "group_id": group_id,
        "status": "未审核",
        "reviewer": "",
        "notes": "",
        "updated_at": "",
    }

def list_review_statuses(action_type: str, group_ids: list[str]) -> dict[str, dict[str, str]]:
    """Load review statuses for a queue page with one database connection."""
    if not group_ids:
        return {}
    conn = connect()
    placeholders = ",".join("?" for _ in group_ids)
    rows = conn.execute(
        f"SELECT action_type,group_id,status,reviewer,notes,updated_at FROM review_actions WHERE action_type=? AND group_id IN ({placeholders})",
        (action_type, *group_ids),
    ).fetchall()
    conn.close()
    return {row["group_id"]: dict(row) for row in rows}

def rollback_change(entity_type: str, entity_id: str, actor: str, reason: str) -> int:
    """Undo the latest audited change for an entity and record the rollback."""
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type=? AND entity_id=? ORDER BY created_at DESC",
        (entity_type, entity_id),
    ).fetchall()
    if not rows:
        raise KeyError(f"No audited change for {entity_type}:{entity_id}")
    changed = 0
    if entity_type == "score":
        current = conn.execute("SELECT * FROM score_components WHERE entity_id=?", (entity_id,)).fetchone()
        if not current:
            raise KeyError(f"No score record for {entity_id}")
        values = {field: current[field] for field in SCORE_FIELDS}
        for row in rows:
            if row["field_name"] in values:
                try:
                    values[row["field_name"]] = int(json.loads(row["old_value"])) if row["old_value"] else None
                except (TypeError, ValueError, json.JSONDecodeError):
                    values[row["field_name"]] = None
        conn.execute(
            "UPDATE score_components SET source_traceability=?, identity_completeness=?, association_certainty=?, result_fidelity=?, method_metadata_completeness=?, independent_verification=?, review_status=?, truth_score_status=?, updated_at=? WHERE entity_id=?",
            (*[values[field] for field in SCORE_FIELDS], "rolled_back", "rolled_back", utc_now(), entity_id),
        )
        changed = len([row for row in rows if row["field_name"] in values])
    elif entity_type == "observation":
        observation = conn.execute("SELECT payload_json, version FROM observations WHERE observation_id=?", (entity_id,)).fetchone()
        # Candidate observation publication creates a dedicated audit event and
        # changes the candidate row to ``published``.  Treat it as a record
        # publication rollback instead of applying the generic field rollback
        # path below.  The old implementation only understood import_publish,
        # so published paper observations could not be safely reverted.
        publish_rows = [row for row in rows if row["field_name"] == "candidate_observation_publish"]
        if publish_rows:
            latest = publish_rows[0]
            if not observation:
                raise KeyError(f"No observation for {entity_id}")
            try:
                old_payload = json.loads(latest["old_value"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                old_payload = {}
            try:
                new_payload = json.loads(latest["new_value"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                new_payload = {}
            candidate_id = str(new_payload.get("candidate_id") or "").strip()
            if not old_payload and int(observation[1] or 0) <= 1:
                conn.execute("DELETE FROM observations WHERE observation_id=?", (entity_id,))
            else:
                conn.execute(
                    "UPDATE observations SET payload_json=?, version=?, published_at=? WHERE observation_id=?",
                    (json.dumps(old_payload, ensure_ascii=False), int(observation[1] or 0) + 1, utc_now(), entity_id),
                )
            if candidate_id:
                conn.execute(
                    "UPDATE candidate_observations SET review_status='approved', reviewer=?, review_notes=?, reviewed_at=? WHERE candidate_id=? AND review_status='published'",
                    (actor or "gui_user", reason or "已回滚正式观察发布", utc_now(), candidate_id),
                )
                conn.execute(
                    "UPDATE field_proposals SET status='approved' WHERE run_id=(SELECT run_id FROM candidate_observations WHERE candidate_id=?) AND status='published'",
                    (candidate_id,),
                )
            conn.execute(
                "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (stable_id("audit", f"rollback_candidate_publish|{entity_id}|{time.time_ns()}"), entity_type, entity_id,
                 "rollback", latest["new_value"], latest["old_value"], reason, latest["evidence_ids"] or "[]",
                 latest["run_id"] or "", actor, utc_now()),
            )
            conn.commit()
            conn.close()
            return 1
        if not observation:
            raise KeyError(f"No observation for {entity_id}")
        payload = json.loads(observation[0])
        import_publish_rows = [row for row in rows if row["field_name"] == "import_publish"]
        if import_publish_rows:
            latest = import_publish_rows[0]
            old_payload = json.loads(latest["old_value"] or "{}")
            if not old_payload and int(observation[1]) <= 1:
                conn.execute("DELETE FROM observations WHERE observation_id=?", (entity_id,))
                changed = 1
            else:
                conn.execute(
                    "UPDATE observations SET payload_json=?, version=?, published_at=? WHERE observation_id=?",
                    (json.dumps(old_payload, ensure_ascii=False), int(observation[1]) + 1, utc_now(), entity_id),
                )
                changed = 1
            conn.execute(
                "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (stable_id("audit", f"rollback_import|{entity_id}|{time.time_ns()}"), entity_type, entity_id,
                 "rollback", latest["new_value"], latest["old_value"], reason, "[]", "", actor, utc_now()),
            )
            conn.commit()
            conn.close()
            return changed
        latest_by_field = {}
        for row in rows:
            latest_by_field.setdefault(row["field_name"], row)
        for field, row in latest_by_field.items():
            payload[field] = json.loads(row["old_value"]) if row["old_value"] else None
        conn.execute("UPDATE observations SET payload_json=?, version=?, published_at=? WHERE observation_id=?", (json.dumps(payload, ensure_ascii=False), observation[1] + 1, utc_now(), entity_id))
        changed = len(latest_by_field)
    else:
        raise ValueError(f"Unsupported rollback entity type: {entity_type}")
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"rollback|{entity_type}|{entity_id}|{time.time_ns()}"), entity_type, entity_id,
         "rollback", "", "restored_previous_values", reason, "[]", "", actor, utc_now()),
    )
    conn.commit()
    conn.close()
    return changed

def get_edits(entity_id: str) -> dict[str, Any]:
    conn = connect()
    row = conn.execute("SELECT * FROM score_components WHERE entity_id=?", (entity_id,)).fetchone()
    conn.close()
    return dict(row) if row else {}

def search_local_data_page(dataset: str, query: str = "", source: str = "",
                           limit: int = 100, offset: int = 0,
                           source_type: str = "", journal: str = "",
                           evidence_tags: list[str] | None = None,
                           review_status: str = "", antigen_class: str = "",
                           antigen_evidence_tags: list[str] | None = None,
                           tag_match_mode: str = "all",
                           label_keys: list[str] | None = None,
                           label_match_mode: str = "all",
                           label_ai_confidence_min: str = "",
                           label_evidence_strength_min: str = "",
                           label_locator_statuses: list[str] | None = None,
                           include_metadata_labels: bool = True) -> dict[str, Any]:
    """Return one local-data page plus its exact filtered record count."""
    kwargs = {
        "source_type": source_type,
        "journal": journal,
        "evidence_tags": evidence_tags,
        "antigen_class": antigen_class,
        "antigen_evidence_tags": antigen_evidence_tags,
        "tag_match_mode": tag_match_mode,
    }
    label_kwargs = {
        "label_keys": label_keys,
        "label_match_mode": label_match_mode,
        "label_ai_confidence_min": label_ai_confidence_min,
        "label_evidence_strength_min": label_evidence_strength_min,
        "label_locator_statuses": label_locator_statuses,
        "include_metadata_labels": include_metadata_labels,
    }
    if dataset == "master" and source_type.strip() == "literature":
        result = search_literature_observation_page(
            query, source, limit, offset, journal, evidence_tags, review_status,
            antigen_class, antigen_evidence_tags, tag_match_mode,
            label_keys, label_match_mode, label_ai_confidence_min, label_evidence_strength_min,
            label_locator_statuses, include_metadata_labels,
        )
        return result
    if dataset == "master" and not source_type.strip():
        # "All source types" must include literature rows, not just the CSV.
        # Merge the SQLite literature layer with the CSV database layer so the
        # source-type selector is presentational and users need not know which
        # physical store a record came from.
        return search_master_all_sources_page(
            query, source, limit, offset, journal, evidence_tags, review_status,
            antigen_class, antigen_evidence_tags, tag_match_mode,
            label_keys, label_match_mode, label_ai_confidence_min, label_evidence_strength_min,
            label_locator_statuses, include_metadata_labels,
        )
    if dataset == "imported":
        kwargs["review_status"] = review_status
        rows = search_imported_records(query, source, limit, offset, **kwargs)
    elif dataset == "observations":
        rows = search_observations(query, source, limit, offset, **kwargs, **label_kwargs)
    elif dataset in {"literature", "literature_candidates"}:
        rows = search_literature_candidates_page(
            query, source, limit, offset, source_type or "literature", journal,
            evidence_tags, review_status, antigen_class, antigen_evidence_tags,
            tag_match_mode, label_keys, label_match_mode, label_ai_confidence_min,
            label_evidence_strength_min, label_locator_statuses, include_metadata_labels,
        )
        return {"rows": rows.get("rows") or [], "total_count": int(rows.get("total_count") or 0)}
    elif dataset == "candidate_observations":
        rows = search_candidate_observations_page(
            query, source, limit, offset, source_type or "literature", journal,
            evidence_tags, review_status, antigen_class, antigen_evidence_tags,
            tag_match_mode, label_keys, label_match_mode, label_ai_confidence_min,
            label_evidence_strength_min, label_locator_statuses, include_metadata_labels,
        )
        result_rows = rows.get("rows") or []
        total_override = int(rows.get("total_count") or 0)
        try:
            fingerprint = DB.stat().st_mtime_ns
        except OSError:
            fingerprint = 0
        return {"rows": result_rows, "total_count": total_override}
    else:
        rows = search_records(query, source, limit, offset, **kwargs)
    if dataset == "observations" and label_keys:
        all_rows = search_observations(query, source, 100000, 0, **kwargs, **label_kwargs)
        return {"rows": rows, "total_count": len(all_rows)}
    try:
        fingerprint_path = DATA if dataset == "master" else DB
        fingerprint = fingerprint_path.stat().st_mtime_ns
    except OSError:
        fingerprint = 0
    cache_key = (
        dataset, query, source, source_type, journal, tuple(evidence_tags or []),
        review_status, antigen_class, tuple(antigen_evidence_tags or []),
        tag_match_mode, fingerprint,
    )
    cache = globals().setdefault("_LOCAL_COUNT_CACHE", {})
    if cache_key not in cache:
        cache[cache_key] = count_local_records(
            dataset, query, source, source_type, journal, evidence_tags,
            review_status, antigen_class, antigen_evidence_tags, tag_match_mode,
        )
        if len(cache) > 64:
            cache.pop(next(iter(cache)))
    total = cache[cache_key]
    return {"rows": rows, "total_count": total}

def merge_pair_evidence(pair_key: str, target_id: str, target_kind: str = "observation",
                        actor: str = "gui_user", reason: str = "") -> dict[str, Any]:
    """Supplement one record with evidence from equivalent records.

    Equivalence is deliberately conservative: the normalized pair_key and the
    reported outcome must match. Source records are never deleted or rewritten;
    the target receives a provenance-preserving union and an audit entry.
    """
    pair_key = str(pair_key or "").strip()
    target_id = str(target_id or "").strip()
    if not pair_key or not target_id:
        raise ValueError("pair_key 和 target_id 不能为空")
    if target_kind not in {"observation", "imported_record"}:
        raise ValueError("target_kind 必须是 observation 或 imported_record")

    conn = connect()
    if target_kind == "observation":
        target = conn.execute("SELECT * FROM observations WHERE observation_id=? AND pair_key=?", (target_id, pair_key)).fetchone()
        rows = conn.execute("SELECT * FROM observations WHERE pair_key=? ORDER BY published_at", (pair_key,)).fetchall()
    else:
        target = conn.execute("SELECT * FROM imported_records WHERE record_id=? AND pair_key=?", (target_id, pair_key)).fetchone()
        rows = conn.execute("SELECT * FROM imported_records WHERE pair_key=? ORDER BY row_number", (pair_key,)).fetchall()
    if not target:
        conn.close()
        raise KeyError(f"找不到目标记录：{target_id}")

    def payload_for(row: sqlite3.Row) -> dict[str, Any]:
        raw = row["payload_json"] if target_kind == "observation" else row["normalized_json"]
        try:
            value = json.loads(raw or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            value = {}
        return value if isinstance(value, dict) else {}

    def outcome_for(payload: dict[str, Any]) -> str:
        return re.sub(r"\s+", " ", str(payload.get("binding_outcome_as_reported") or "").strip().lower())

    target_payload = payload_for(target)
    target_outcome = outcome_for(target_payload)
    equivalent: list[tuple[sqlite3.Row, dict[str, Any]]] = []
    conflicts: list[dict[str, Any]] = []
    for row in rows:
        payload = payload_for(row)
        outcome = outcome_for(payload)
        row_id = row["observation_id"] if target_kind == "observation" else row["record_id"]
        if outcome == target_outcome:
            equivalent.append((row, payload))
        else:
            conflicts.append({
                "id": row_id,
                "outcome": payload.get("binding_outcome_as_reported", ""),
            })

    def as_list(value: Any) -> list[Any]:
        if isinstance(value, list):
            return value
        try:
            parsed = json.loads(value or "[]")
            return parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError, json.JSONDecodeError):
            return []

    tags: list[str] = []
    evidence_ids: list[str] = []
    antigen_evidence_tags: list[str] = []
    antigen_classes: list[str] = []
    source_rows: list[dict[str, Any]] = []
    for row, payload in equivalent:
        row_tags = payload.get("evidence_tags", [])
        if target_kind == "imported_record":
            row_tags = row["evidence_tags"] or row_tags
        for tag in as_list(row_tags):
            if str(tag) and str(tag) not in tags:
                tags.append(str(tag))
        for evidence_id in as_list(payload.get("evidence_ids", [])):
            if str(evidence_id) and str(evidence_id) not in evidence_ids:
                evidence_ids.append(str(evidence_id))
        for tag in as_list(payload.get("antigen_evidence_tags", [])):
            if str(tag) and str(tag) not in antigen_evidence_tags:
                antigen_evidence_tags.append(str(tag))
        antigen_class = str(payload.get("antigen_class") or "").strip()
        if antigen_class and antigen_class not in antigen_classes:
            antigen_classes.append(antigen_class)
        row_id = row["observation_id"] if target_kind == "observation" else row["record_id"]
        source_rows.append({
            "record_id": row_id,
            "source_database": row["source_database"] if target_kind == "observation" else row["source_database"],
            "source_record_id": row["source_record_id"] if target_kind == "observation" else row["source_record_id"],
            "source_reference": payload.get("source_reference", ""),
            "journal": payload.get("journal", "") if target_kind == "observation" else row["journal"] or payload.get("journal", ""),
            "source_type": payload.get("source_type", "") if target_kind == "observation" else row["source_type"],
            "antigen_class": antigen_class,
            "antigen_evidence_tags": as_list(payload.get("antigen_evidence_tags", [])),
        })
    # Preserve any previous merge provenance and add only new source rows.
    existing_sources = target_payload.get("evidence_sources", [])
    if not isinstance(existing_sources, list):
        existing_sources = []
    merged_sources: list[dict[str, Any]] = []
    seen_source_ids: set[str] = set()
    for source in [*existing_sources, *source_rows]:
        source_id = str(source.get("record_id", ""))
        if source_id and source_id not in seen_source_ids:
            seen_source_ids.add(source_id)
            merged_sources.append(source)
    target_payload["evidence_tags"] = tags
    target_payload["evidence_ids"] = evidence_ids
    target_payload["antigen_evidence_tags"] = antigen_evidence_tags
    if antigen_classes:
        if not target_payload.get("antigen_class"):
            target_payload["antigen_class"] = antigen_classes[0]
        if len(antigen_classes) > 1:
            target_payload["antigen_class_conflicts"] = antigen_classes
    target_payload["evidence_sources"] = merged_sources
    target_payload["evidence_merge_count"] = len(merged_sources)
    target_payload["evidence_merged_at"] = utc_now()

    old_payload = target["payload_json"] if target_kind == "observation" else target["normalized_json"]
    if target_kind == "observation":
        version = int(target["version"]) + 1
        conn.execute(
            "UPDATE observations SET payload_json=?,version=?,published_at=? WHERE observation_id=?",
            (json.dumps(target_payload, ensure_ascii=False), version, utc_now(), target_id),
        )
        entity_type = "observation"
    else:
        conn.execute(
            "UPDATE imported_records SET evidence_tags=?,normalized_json=? WHERE record_id=?",
            (json.dumps(tags, ensure_ascii=False), json.dumps(target_payload, ensure_ascii=False), target_id),
        )
        entity_type = "imported_record"
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"merge_evidence|{target_kind}|{target_id}|{time.time_ns()}"),
         entity_type, target_id, "evidence_merge", old_payload,
         json.dumps(target_payload, ensure_ascii=False),
         reason or "相同 TCR-pMHC 记录补充跨来源真实性证据",
         json.dumps(evidence_ids, ensure_ascii=False), "", actor, utc_now()),
    )
    conn.commit()
    conn.close()
    return {
        "status": "merged",
        "target_id": target_id,
        "target_kind": target_kind,
        "pair_key": pair_key,
        "merged_record_ids": [str(row["observation_id"] if target_kind == "observation" else row["record_id"]) for row, _ in equivalent],
        "evidence_tags": tags,
        "evidence_ids": evidence_ids,
        "antigen_evidence_tags": antigen_evidence_tags,
        "antigen_classes": antigen_classes,
        "evidence_source_count": len(merged_sources),
        "conflicts_kept_separate": conflicts,
        "requires_human_review": target_kind == "imported_record" and target["review_status"] == "pending",
    }

def get_source_file(path: str) -> dict[str, Any]:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    result = {"path": str(candidate), "exists": candidate.exists()}
    if candidate.exists() and candidate.is_file():
        result["size_bytes"] = candidate.stat().st_size
    return result

def get_source_locator(path: str = "", record_id: str = "", batch_id: str = "",
                       evidence_id: str = "") -> dict[str, Any]:
    """Resolve a stable source locator for an imported row or evidence item."""
    conn = connect()
    result: dict[str, Any] = {
        "path": str(path or ""), "record_id": str(record_id or ""),
        "batch_id": str(batch_id or ""), "evidence_id": str(evidence_id or ""),
        "source_file_id": "", "source_locator": "", "source_sha256": "", "source_release": "", "row_number": None,
        "evidence_locator": "", "requires_review": True,
    }
    if evidence_id:
        row = conn.execute(
            "SELECT evidence_id,study_id,source_path,source_url,locator,content_hash FROM evidence_items WHERE evidence_id=?",
            (evidence_id,),
        ).fetchone()
        if row:
            result.update({
                "study_id": row["study_id"] or "", "path": row["source_path"] or "",
                "source_url": row["source_url"] or "", "evidence_locator": row["locator"] or "",
                "content_hash": row["content_hash"] or "", "source_locator": row["locator"] or "",
            })
    if record_id:
        row = conn.execute(
            "SELECT r.record_id,r.batch_id,r.row_number,r.source_record_id,r.source_database,r.journal,b.path,b.sha256,b.release "
            "FROM imported_records r JOIN import_batches b ON b.batch_id=r.batch_id WHERE r.record_id=?",
            (record_id,),
        ).fetchone()
        if row:
            result.update({
                "record_id": row["record_id"], "batch_id": row["batch_id"],
                "row_number": int(row["row_number"]), "source_record_id": row["source_record_id"] or "",
                "source_database": row["source_database"] or "", "journal": row["journal"] or "",
                "path": row["path"] or result.get("path", ""), "source_sha256": row["sha256"] or "",
                "source_release": row["release"] or "",
                "source_file_id": stable_id("file", str(row["path"] or "")),
                "source_locator": f"{row['path']}#row={row['row_number']}",
            })
    if batch_id and not result.get("source_locator"):
        row = conn.execute("SELECT path,sha256,row_count,source_database,release FROM import_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if row:
            result.update({
                "path": row["path"] or result.get("path", ""), "source_sha256": row["sha256"] or "",
                "row_count": int(row["row_count"] or 0), "source_database": row["source_database"] or "",
                "release": row["release"] or "", "source_release": row["release"] or "",
                "source_file_id": stable_id("file", str(row["path"] or "")),
                "source_locator": row["path"] or "",
            })
    if result.get("path") and not result.get("source_sha256"):
        source_row = conn.execute("SELECT sha256 FROM source_files WHERE path=?", (result["path"],)).fetchone()
        if source_row:
            result["source_sha256"] = source_row[0] or ""
    if result.get("path") or result.get("source_sha256"):
        source_row = conn.execute(
            "SELECT file_id,sha256 FROM source_files WHERE path=? OR (sha256<>'' AND sha256=?) ORDER BY imported_at DESC LIMIT 1",
            (result.get("path", ""), result.get("source_sha256", "")),
        ).fetchone()
        if source_row:
            result["source_file_id"] = source_row["file_id"] or result.get("source_file_id", "")
            result["source_sha256"] = source_row["sha256"] or result.get("source_sha256", "")
    conn.close()
    return result

def search_unprocessed_pubmed_articles(term: str, retmax: int = 20, retstart: int = 0,
                                       mindate: str = "", maxdate: str = "",
                                       data_profile: str = "peptide_observation",
                                       progress_callback=None,
                                       pause_callback=None,
                                       cancel_callback=None) -> list[dict[str, Any]]:
    """Search PubMed pages until ``retmax`` new, uncached papers are found."""
    requested = max(1, min(int(retmax), 100))
    offset = max(0, int(retstart))
    output: list[dict[str, Any]] = []
    page_size = 100
    while len(output) < requested:
        batch = search_pubmed_articles(
            term, page_size, offset, mindate, maxdate,
            progress_callback=progress_callback,
            pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
        if callable(cancel_callback) and cancel_callback():
            break
        if not batch:
            break
        eligible = filter_unprocessed_literature_items(
            batch, data_profile, exclude_cached=True,
        )
        output.extend(eligible)
        offset += len(batch)
        if callable(progress_callback):
            try:
                progress_callback({
                    "stage": "source_search", "source": "pubmed",
                    "title": "检索未抽取论文", "status": "running",
                    "detail": f"本页跳过 {len(batch) - len(eligible)} 篇已完成或正在处理的论文，已找到 {len(output)} 篇未抽取论文",
                })
            except Exception:
                pass
        if len(batch) < page_size:
            break
    return output[:requested]

def get_latest_literature_search() -> dict[str, Any] | None:
    """Return the newest saved batch that has at least one paper."""
    rows = list_literature_searches(limit=1, include_empty=False)
    return rows[0] if rows else None

def load_literature_search(search_id: str, limit: int = 5000) -> dict[str, Any] | None:
    """Load one literature batch and its candidates from the local database."""
    search_key = str(search_id or "").strip()
    if not search_key:
        return None
    conn = connect()
    row = conn.execute(
        "SELECT search_id,query,sources_json,last_run_at,created_at,updated_at "
        "FROM literature_searches WHERE search_id=?",
        (search_key,),
    ).fetchone()
    if row is None:
        conn.close()
        return None
    hit_sources = conn.execute(
        "SELECT candidate_id,source FROM literature_search_hits "
        "WHERE search_id=? ORDER BY seen_at DESC",
        (search_key,),
    ).fetchall()
    source_map: dict[str, list[str]] = {}
    for hit in hit_sources:
        candidate_id = str(hit["candidate_id"] or "")
        source = str(hit["source"] or "")
        if candidate_id and source:
            source_map.setdefault(candidate_id, [])
            if source not in source_map[candidate_id]:
                source_map[candidate_id].append(source)
    progress_row = conn.execute(
        "SELECT pubmed_offset,europepmc_page,crossref_cursor,openalex_page,"
        "pubmed_exhausted,europepmc_exhausted,crossref_exhausted,openalex_exhausted "
        "FROM literature_search_progress WHERE search_id=?",
        (search_key,),
    ).fetchone()
    conn.close()
    metadata = dict(row)
    metadata["sources"] = _literature_sources(metadata.pop("sources_json", "[]"))
    progress = dict(_LITERATURE_PROGRESS_DEFAULTS)
    if progress_row is not None:
        progress.update(dict(progress_row))
    candidates = list_literature_candidates(search_key, "", max(1, min(int(limit), 100000)))
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "")
        sources = source_map.get(candidate_id)
        if sources:
            candidate["sources"] = sources
    metadata["progress"] = progress
    metadata["candidate_count"] = len(candidates)
    metadata["candidates"] = candidates
    return metadata

def save_literature_article_batch(query: str, articles: list[dict[str, Any]],
                                  source: str = "pubmed") -> dict[str, Any]:
    """Persist a directly searched article list as an extractable paper batch.

    The lightweight PubMed search used by the paper page returns metadata
    without going through the multi-index harvest path.  Persisting those
    rows here gives them stable candidate IDs, source provenance and a
    search scope so the same download/extraction controls work immediately.
    """
    source_key = str(source or "pubmed").strip().lower() or "pubmed"
    search_id = save_literature_search(str(query or ""), [source_key])
    now = utc_now()
    persisted_ids: list[str] = []
    conn = connect()
    for raw_item in articles or []:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        item_source = str(item.get("source") or source_key).strip().lower()
        pmid = str(item.get("pmid") or "").strip()
        doi = str(item.get("doi") or "").strip().lower().replace("https://doi.org/", "")
        title = str(item.get("title") or "").strip()
        external_id = str(item.get("external_id") or pmid or doi or title).strip()
        if not external_id:
            continue
        canonical_value = pmid or doi or re.sub(r"\W+", "", title.lower()) or external_id
        canonical_id = stable_id("paper", canonical_value)
        candidate_id = stable_id("lit", canonical_id)
        existing = conn.execute(
            "SELECT candidate_id FROM literature_candidates WHERE canonical_id=? OR (source=? AND external_id=?)",
            (canonical_id, item_source, external_id),
        ).fetchone()
        if existing:
            candidate_id = str(existing[0])
        item.update({
            "source": item_source, "external_id": external_id,
            "pmid": pmid, "doi": doi, "candidate_id": candidate_id,
        })
        if item_source == "pubmed" and pmid and not str(item.get("abstract_url") or "").strip():
            item["abstract_url"] = pubmed_abstract_url(pmid)
        conn.execute(
            "INSERT INTO literature_candidates(candidate_id,search_id,source,external_id,pmid,doi,title,journal,year,authors,abstract_url,fulltext_url,open_access,metadata_json,canonical_id,abstract_text,fulltext_status,first_seen_at,last_seen_at,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(candidate_id) DO UPDATE SET search_id=excluded.search_id,source=excluded.source,external_id=excluded.external_id,pmid=excluded.pmid,doi=excluded.doi,title=excluded.title,journal=excluded.journal,year=excluded.year,authors=excluded.authors,abstract_url=excluded.abstract_url,fulltext_url=excluded.fulltext_url,open_access=excluded.open_access,metadata_json=excluded.metadata_json,canonical_id=excluded.canonical_id,abstract_text=excluded.abstract_text,fulltext_status=excluded.fulltext_status,last_seen_at=excluded.last_seen_at,status=CASE WHEN literature_candidates.status IN ('selected','extracting','extracted','error') THEN literature_candidates.status ELSE excluded.status END",
            (candidate_id, search_id, item_source, external_id, pmid, doi,
             title, item.get("journal", ""), item.get("year", ""), item.get("authors", ""),
             item.get("abstract_url", ""), item.get("fulltext_url", ""), int(bool(item.get("open_access"))),
             json.dumps(item, ensure_ascii=False), canonical_id, item.get("abstract_text", ""),
             "open" if item.get("open_access") else "metadata_only", now, now, "discovered"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO literature_search_hits(search_id,candidate_id,source,external_id,seen_at,metadata_json) VALUES (?,?,?,?,?,?)",
            (search_id, candidate_id, item_source, external_id, now, json.dumps(item, ensure_ascii=False)),
        )
        if pmid or doi:
            study_id = f"PMID:{pmid}" if pmid else f"DOI:{doi}"
            conn.execute(
                "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(study_id) DO UPDATE SET pmid=COALESCE(NULLIF(excluded.pmid,''),studies.pmid),doi=COALESCE(NULLIF(excluded.doi,''),studies.doi),title=COALESCE(NULLIF(excluded.title,''),studies.title),journal=COALESCE(NULLIF(excluded.journal,''),studies.journal),year=COALESCE(NULLIF(excluded.year,''),studies.year),source_url=COALESCE(NULLIF(excluded.source_url,''),studies.source_url),updated_at=excluded.updated_at",
                (study_id, pmid, doi, title, item.get("journal", ""), item.get("year", ""),
                 item.get("source_url", "") or item.get("abstract_url", "") or item.get("fulltext_url", ""),
                 "discovered", now),
            )
        persisted_ids.append(candidate_id)
    conn.execute("UPDATE literature_searches SET last_run_at=?,updated_at=? WHERE search_id=?", (now, now, search_id))
    conn.commit()
    conn.close()
    rows = list_literature_candidates(search_id, limit=max(1, len(persisted_ids))) if persisted_ids else []
    return {"search_id": search_id, "candidate_ids": persisted_ids, "candidates": rows}

def run_literature_pipeline(query: str, search_id: str | None = None,
                            sources: list[str] | None = None,
                            data_profile: str = "peptide_observation",
                            download_open_access: bool = True,
                            create_extraction_task: bool = True,
                            max_records: int = 1000,
                            processing_mode: str = "unprocessed",
                            candidate_ids: list[str] | None = None,
                            provider_name: str = "openai", model: str | None = None,
                            base_url: str | None = None, protocol: str | None = None,
                            reasoning_effort: str | None = None,
                            conversation_id: str = "", parent_run_id: str = "",
                            progress_callback=None,
                            pause_callback=None,
                            cancel_callback=None) -> dict[str, Any]:
    """Discover, cache and prepare a resumable extraction task.

    The search/download phase is safe to run automatically.  Model extraction
    is represented as an ``awaiting_approval`` task and is never started by
    this function.
    """
    query_text = simplify_literature_query(str(query or "").strip())
    if not query_text:
        raise ValueError("论文检索主题不能为空")

    def pipeline_event(event: dict[str, Any] | None) -> None:
        if not isinstance(event, dict):
            return
        payload = dict(event)
        if parent_run_id:
            payload.setdefault("run_id", parent_run_id)
        _emit_agent_event(progress_callback, payload)

    pipeline_event({"stage": "search", "title": "检索论文", "detail": "开始跨数据库检索", "status": "running"})
    result = harvest_literature(
        query_text,
        sources or ["pubmed", "europepmc", "crossref", "openalex"],
        max_records=max(1, min(int(max_records or 1000), 1000)),
        continue_search=bool(search_id),
        download_open_access=bool(download_open_access),
        search_id=search_id,
        data_profile=data_profile,
        only_unprocessed=True,
        progress_callback=pipeline_event,
        pause_callback=pause_callback,
        cancel_callback=cancel_callback,
    )
    download_info = result.get("download_summary") if isinstance(result.get("download_summary"), dict) else {}
    pipeline_event({
        "stage": "download",
        "title": "论文下载阶段完成",
        "detail": (
            f"成功 {int(download_info.get('downloaded_count') or 0):,} 篇，"
            f"跳过 {int(download_info.get('skipped_count') or 0):,} 篇，"
            f"暂不可用 {int(download_info.get('unavailable_count') or 0):,} 篇，"
            f"失败 {int(download_info.get('failed_count') or 0):,} 篇"
        ),
        "status": "needs_review" if download_info.get("failed_count") or download_info.get("unavailable_count") else "completed",
    })
    pipeline_event({
        "stage": "labels",
        "title": "生成标签建议",
        "detail": f"已对 {len(result.get('candidates') or []):,} 篇论文运行标题和摘要标签规则；标签仍需人工确认",
        "status": "completed",
    })
    result["pipeline"] = True
    if result.get("cancelled"):
        result["status"] = "cancelled"
        result["needs_review"] = True
        result["extraction_task_id"] = ""
        result["message"] = "论文检索已停止；已保存停止前获得的文献结果，未创建抽取任务。"
        return result
    if result.get("paused"):
        result["status"] = "paused"
        result["needs_review"] = True
        result["extraction_task_id"] = ""
        result["message"] = "论文检索已暂停；已保存暂停前获得的文献结果，恢复检索后再创建抽取任务。"
        return result
    result["data_profile"] = literature_processing_profile(data_profile)
    rows = result.get("all_candidates") if isinstance(result.get("all_candidates"), list) else result.get("candidates", [])
    if candidate_ids:
        allowed = {str(item).strip() for item in candidate_ids if str(item).strip()}
        rows = [item for item in rows if str(item.get("candidate_id", "")) in allowed]
    # Only papers whose full text was actually cached are eligible for the
    # extraction task. Metadata-only, paywalled, blocked, or failed downloads
    # remain in the literature review list but must not be presented as ready
    # for AI extraction.
    ready_rows = [
        item for item in rows
        if isinstance(item, dict)
        and str(item.get("candidate_id") or "").strip()
        and str(item.get("download_status") or "").lower() in {"downloaded", "cached"}
        and str(item.get("fulltext_status") or "").lower() != "abstract_downloaded"
    ]
    ids = [str(item.get("candidate_id")) for item in ready_rows]
    result["extraction_eligible_count"] = len(ids)
    result["extraction_ineligible_count"] = max(0, len(rows) - len(ids))
    extraction_task_id = ""
    if create_extraction_task and ids:
        extraction_task_id = enqueue_task(
            "extract_literature", {
                "instruction": f"抽取论文的{literature_data_profile(data_profile)['label']}数据",
                "scope": query_text, "search_id": str(result.get("search_id") or search_id or ""),
                "candidate_ids": ids, "data_profile": literature_processing_profile(data_profile),
                "processing_mode": processing_mode, "include_abstract": False,
                "conversation_id": conversation_id, "parent_run_id": parent_run_id,
                "base_url": base_url, "protocol": protocol, "reasoning_effort": reasoning_effort,
            }, "candidate", provider_name, model, status="awaiting_approval",
            conversation_id=conversation_id, skill_id="tcr_pmhc_workflow",
            parent_run_id=parent_run_id, requires_approval=True,
        )
    result["extraction_task_id"] = extraction_task_id
    result["extraction_task_status"] = "awaiting_approval" if extraction_task_id else ""
    result["extraction_candidate_ids"] = ids
    result["message"] = (
        f"来源命中记录 {result.get('source_record_count', result.get('discovered_count', len(rows)))} 条，新增唯一论文 {result.get('new_count', len(rows))} 篇；"
        f"其中 {len(ids)} 篇已缓存全文并创建抽取任务，等待确认。"
        if extraction_task_id else
        "已完成论文检索和缓存，但当前没有已缓存全文的候选论文可创建抽取任务。"
    )
    pipeline_event({
        "stage": "pipeline", "title": "抽取任务已创建",
        "detail": f"候选 {len(ids)} 篇；状态：等待确认；任务：{extraction_task_id or '无'}",
        "status": "needs_review" if extraction_task_id else "completed",
    })
    return result

def get_literature_field_status(candidate_id: str, data_profile: str = "peptide_observation") -> dict[str, Any]:
    """Return field-level status and evidence links for one paper."""
    candidate_key = str(candidate_id or "").strip()
    profile_key = literature_processing_profile(data_profile)
    conn = connect()
    rows = conn.execute(
        "SELECT field_name,status,value_json,evidence_ids,locator,rationale,updated_at FROM literature_field_status WHERE candidate_id=? AND data_profile=? ORDER BY field_name",
        (candidate_key, profile_key),
    ).fetchall()
    conn.close()
    fields: dict[str, Any] = {}
    for row in rows:
        try:
            value = json.loads(row["value_json"] or "null")
        except (TypeError, ValueError, json.JSONDecodeError):
            value = row["value_json"] or ""
        try:
            evidence_ids = json.loads(row["evidence_ids"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            evidence_ids = []
        fields[str(row["field_name"])] = {
            "status": row["status"], "value": value, "evidence_ids": evidence_ids,
            "locator": row["locator"] or "", "rationale": row["rationale"] or "",
            "updated_at": row["updated_at"] or "",
        }
    covered = sum(1 for item in fields.values() if item.get("status") == "candidate_evidence")
    return {"candidate_id": candidate_key, "data_profile": profile_key,
            "covered": covered, "total": len(fields), "fields": fields}

def list_unprocessed_literature_candidates(data_profile: str = "peptide_observation",
                                           limit: int = 100000) -> list[dict[str, Any]]:
    """Return one global pool of papers still pending for a data profile.

    Search batches are provenance and pagination records. They must not split
    the user's working queue: a new search adds candidates to this same pool,
    while the profile-specific processing state decides what remains eligible.
    """
    return list_literature_candidates_for_processing(
        search_id="", data_profile=data_profile, processing_mode="unprocessed",
        candidate_ids=None, limit=limit,
    )

def list_completed_literature_candidates(data_profile: str = "peptide_observation",
                                          limit: int = 100000) -> list[dict[str, Any]]:
    """Return papers completed for one extraction profile, newest first."""
    profile_key = literature_processing_profile(data_profile)
    conn = connect()
    rows = conn.execute(
        "SELECT c.*, p.status AS profile_status, p.last_run_id AS profile_last_run_id, "
        "p.proposal_count AS profile_proposal_count, p.last_error AS profile_last_error "
        "FROM literature_candidates c JOIN literature_processing_state p "
        "ON p.candidate_id=c.candidate_id WHERE p.data_profile=? AND p.status='completed' "
        "ORDER BY p.updated_at DESC, c.year DESC, c.last_seen_at DESC LIMIT ?",
        (profile_key, max(1, min(int(limit), 100000))),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def literature_extraction_summary(search_id: str = "") -> dict[str, int]:
    """Return extraction state counts for one search task.

    Counts are derived from the database instead of the currently visible
    table page, so the GUI can explain completed, retryable, skipped, and
    failed work without loading every candidate into memory.
    """
    conn = connect()
    params: list[Any] = []
    where = ""
    if search_id:
        where = (
            "WHERE EXISTS (SELECT 1 FROM literature_search_hits h "
            "WHERE h.candidate_id=c.candidate_id AND h.search_id=?)"
        )
        params.append(search_id)
    rows = conn.execute(
        f"SELECT status, extraction_status, COUNT(*) AS count "
        f"FROM literature_candidates c {where} GROUP BY status, extraction_status",
        tuple(params),
    ).fetchall()
    conn.close()
    summary: dict[str, int] = {}
    for row in rows:
        key = f"{row['status']}:{row['extraction_status']}"
        summary[key] = int(row["count"] or 0)
    return summary

def list_literature_download_attempts(candidate_id: str = "", limit: int = 500) -> list[dict[str, Any]]:
    conn = connect()
    if candidate_id:
        rows = conn.execute(
            "SELECT * FROM literature_download_attempts WHERE candidate_id=? ORDER BY started_at DESC LIMIT ?",
            (str(candidate_id), max(1, int(limit))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM literature_download_attempts ORDER BY started_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def bind_literature_document(candidate_id: str, path: str, source_note: str = "") -> dict[str, Any]:
    """Bind a user-provided PDF/XML/TXT to a paper candidate after URL failure."""
    candidate_key = str(candidate_id or "").strip()
    source_path = Path(path).expanduser()
    if not candidate_key:
        raise ValueError("candidate_id 不能为空")
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(f"找不到本地论文文件：{source_path}")
    conn = connect()
    row = conn.execute("SELECT * FROM literature_candidates WHERE candidate_id=?", (candidate_key,)).fetchone()
    conn.close()
    if not row:
        raise KeyError(f"Unknown literature candidate: {candidate_key}")
    suffix = source_path.suffix.lower() if source_path.suffix.lower() in {".pdf", ".xml", ".txt", ".html"} else ".bin"
    target = _literature_cache_dir() / f"{candidate_key}{suffix}"
    shutil.copy2(source_path, target)
    parsed = _persist_downloaded_evidence({**dict(row), "candidate_id": candidate_key}, target, f"manual://{source_path}")
    if not parsed.get("evidence"):
        target.unlink(missing_ok=True)
        error = str(parsed.get("error") or "本地文件没有可定位正文")
        conn = connect()
        conn.execute(
            "UPDATE literature_candidates SET download_status='error',fulltext_status='error',last_error=? WHERE candidate_id=?",
            (error, candidate_key),
        )
        conn.commit()
        conn.close()
        raise ValueError(error)
    content = target.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    now = utc_now()
    conn = connect()
    conn.execute(
        "UPDATE literature_candidates SET download_status='downloaded',downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,downloaded_at=?,fulltext_status='downloaded',fulltext_url=?,last_error='' WHERE candidate_id=?",
        (str(target), digest, len(content), now, f"manual://{source_path}", candidate_key),
    )
    conn.commit()
    conn.close()
    _record_download_attempt(
        candidate_key, f"manual://{source_path}", 1, "bound",
        content_type="application/octet-stream", error=source_note,
        started_at=now, finished_at=now, selected=True,
    )
    return {
        "candidate_id": candidate_key, "download_status": "downloaded",
        "downloaded_path": str(target), "downloaded_bytes": len(content),
        "downloaded_sha256": digest, "evidence_count": len(parsed.get("evidence", [])),
        "source_path": str(source_path),
    }

def confirm_literature_label(candidate_id: str, namespace: str, label_key: str,
                             approved: bool, reviewer: str = "gui_user") -> None:
    conn = connect()
    row = conn.execute(
        "SELECT label_id,review_status,evidence_id FROM literature_labels WHERE candidate_id=? AND namespace=? AND label_key=?",
        (candidate_id, namespace, label_key),
    ).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown literature label: {candidate_id}/{namespace}/{label_key}")
    # Rule-derived labels usually come from title/abstract metadata and do
    # not prove a paper-level fact. Keep those confirmations visibly separate
    # so strict evidence filtering cannot mistake them for source-verified labels.
    status = ("confirmed" if row["evidence_id"] else "confirmed_metadata") if approved else "rejected"
    conn.execute(
        "UPDATE literature_labels SET review_status=?,reviewer=?,reviewed_at=? WHERE candidate_id=? AND namespace=? AND label_key=?",
        (status, reviewer, utc_now(), candidate_id, namespace, label_key),
    )
    assignment_status = status
    assignment_label_key = LEGACY_LABEL_TO_BUILTIN.get(str(label_key or ""), str(label_key or ""))
    conn.execute(
        "UPDATE label_assignments SET review_status=?,reviewer=?,reviewed_at=?,updated_at=? WHERE subject_type='literature_candidate' AND subject_id=? AND label_id=(SELECT label_id FROM label_definitions WHERE label_key=?) AND review_status IN ('suggested','confirmed','confirmed_metadata')",
        (assignment_status, reviewer or "gui_user", utc_now(), utc_now(), candidate_id, assignment_label_key),
    )
    conn.execute(
        "UPDATE literature_candidates SET label_status=? WHERE candidate_id=?",
        ("confirmed" if approved else "reviewed", candidate_id),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"literature_label|{row['label_id']}|{time.time_ns()}"),
         "literature_label", str(row["label_id"]), "review_status", row["review_status"],
         status, "文献标签人工确认（有原文证据则为 confirmed，否则仅为元数据确认）", "[]", "", reviewer or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()

def fetch_pubmed_abstract(pmid: str) -> dict[str, Any]:
    """Fetch a PubMed abstract as evidence-ready document text."""
    value = str(pmid or "").strip()
    if not value:
        raise ValueError("PMID 不能为空")
    url = pubmed_abstract_url(value)
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    article = root.find(".//PubmedArticle")
    if article is None:
        raise ValueError(f"PubMed 未返回 PMID {value} 的文章记录")
    title = " ".join("".join(node.itertext()) for node in article.findall(".//ArticleTitle")).strip()
    abstract_parts = []
    for node in article.findall(".//Abstract/AbstractText"):
        label = str(node.attrib.get("Label", "")).strip()
        text = " ".join("".join(node.itertext()).split())
        if text:
            abstract_parts.append(f"{label}: {text}" if label else text)
    abstract = "\n".join(abstract_parts)
    if not abstract:
        abstract = "该 PMID 没有可获取的摘要文本，请下载全文 PDF 后再抽取。"
    return {
        "source": url,
        "source_url": url,
        "pmid": value,
        "title": title,
        "text": abstract,
        "locator": f"PMID {value} abstract",
        "pages": [{"locator": f"PMID {value} abstract", "text": abstract}],
    }

def fetch_article_metadata(pmid: str) -> dict[str, Any]:
    response = requests.get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        params={"db": "pubmed", "id": pmid, "retmode": "json"}, timeout=20,
    )
    response.raise_for_status()
    data = response.json().get("result", {}).get(str(pmid), {})
    metadata = {"pmid": pmid, "title": data.get("title", ""), "journal": data.get("fulljournalname", ""),
                "year": data.get("pubdate", ""), "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"}
    study_id = f"PMID:{pmid}"
    conn = connect()
    conn.execute(
        "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(study_id) DO UPDATE SET pmid=excluded.pmid,title=excluded.title,journal=excluded.journal,year=excluded.year,source_url=excluded.source_url,updated_at=excluded.updated_at",
        (study_id, str(pmid), "", metadata["title"], metadata["journal"], metadata["year"], metadata["source_url"], "metadata", utc_now()),
    )
    conn.commit()
    conn.close()
    metadata["study_id"] = study_id
    return metadata

def open_document_for_agent(arguments: dict[str, Any]) -> dict[str, Any]:
    session = _document_agent_session(
        str(arguments.get("session_id") or ""), str(arguments.get("path_or_url") or ""),
    )
    return {
        "session_id": session.get("session_id"), "source": session.get("source"),
        "page_count": len(session.get("pages", []) or []),
        "locators": [str(item.get("locator") or "") for item in (session.get("pages", []) or [])[:80]],
        "message": "论文已打开；请继续使用 read_document 或 search_document 读取相关片段。",
    }

def read_document_for_agent(arguments: dict[str, Any]) -> dict[str, Any]:
    return _document_agent_read_payload(arguments, search=False)

def search_document_for_agent(arguments: dict[str, Any]) -> dict[str, Any]:
    return _document_agent_read_payload(arguments, search=True)

def list_provider_models(api_key: str | None = None, base_url: str | None = None,
                         provider_name: str = "openai") -> dict[str, Any]:
    """Read models, with a manual preset fallback for relays that hide /models."""
    key = api_key or os.getenv("OPENAI_API_KEY")
    if not key:
        raise ValueError("未检测到接口密钥")
    raw = normalize_openai_base_url(
        base_url or default_base_url_for_provider(provider_name)
    )
    candidates = []
    for suffix in ("/models", "/v1/models"):
        url = raw + suffix if raw else "https://api.openai.com" + suffix
        if url not in candidates:
            candidates.append(url)
    errors = []
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    for url in candidates:
        try:
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, list):
                rows = payload
            elif isinstance(payload, dict):
                rows = payload.get("data") or payload.get("models") or payload.get("result") or []
            else:
                rows = []
            models = []
            for row in rows:
                value = (
                    row.get("id") or row.get("name") or row.get("model")
                    if isinstance(row, dict) else row
                )
                if value and str(value) not in models:
                    models.append(str(value))
            if models:
                provider_models = sorted(models)
                # A gateway's /models response is often scoped to one
                # channel, incomplete, or disabled entirely.  Keep the
                # known model presets in the editable selector as well, so a
                # user can test another channel/model without losing it from
                # the UI.  ``provider_models`` remains available for an
                # accurate display of what the endpoint advertised.
                merged_models = sorted(set(provider_models).union(MODEL_PRESETS))
                return {
                    "status": "ok", "models": merged_models,
                    "provider_models": provider_models, "url": url,
                    "model_source": "provider_plus_local_presets",
                }
            errors.append(f"{url}: 未返回模型")
        except Exception as exc:
            status = getattr(exc, "response", None)
            status_code = getattr(status, "status_code", None)
            suffix = f" [HTTP {status_code}]" if status_code else ""
            errors.append(f"{url}: {exc}{suffix}")
    presets = list(MODEL_PRESETS)
    provider_id = str(provider_name or "openai").strip().lower()
    warning = (
        "服务商拒绝模型列表接口；以下是可手动验证的模型预设，实际可用模型取决于当前 API Key 的渠道。"
        if provider_id in {"codebestie", "code bestie"} else
        "服务商未提供可读取的模型列表；以下模型需要逐个测试确认。"
    )
    return {
        "status": "fallback",
        "models": presets,
        "model_source": "local_presets",
        "warning": warning,
        "errors": errors,
        "url": "",
    }

def test_provider_connection(provider_name: str = "openai", model: str | None = None,
                             base_url: str | None = None, protocol: str | None = None,
                             reasoning_effort: str | None = None) -> dict[str, Any]:
    """Make a minimal authenticated request without changing curation data."""
    if not os.getenv("OPENAI_API_KEY"):
        raise ValueError("未检测到 OPENAI_API_KEY")
    provider = provider_from_name(
        provider_name, base_url=base_url, protocol=protocol,
        reasoning_effort=reasoning_effort,
    )
    if isinstance(provider, OpenAIProvider):
        response = provider.answer("请只回复：连接正常", model)
        return {
            "status": "ok",
            "provider": provider.name,
            "model": model or default_model_for_provider(provider_name),
            "base_url": provider.base_url,
            "resolved_base_url": provider.last_endpoint,
            "protocol": protocol or os.getenv("OPENAI_PROTOCOL", "auto"),
            "resolved_protocol": provider.last_protocol or (protocol or os.getenv("OPENAI_PROTOCOL", "auto")),
            "reasoning_effort": provider.reasoning_effort,
            "reasoning_requested": provider.reasoning_requested,
            "reasoning_applied": provider.reasoning_applied,
            "reasoning_fallback_reason": provider.reasoning_fallback_reason,
            "reasoning_summary_available": bool(provider.last_reasoning_summary),
            "response": response[:200],
        }
    raise ValueError(f"Provider {provider_name} 不支持连接测试")

def _legacy_run_agent(task_type: str, context: dict[str, Any], mode: str = "candidate",
              provider_name: str = "openai", model: str | None = None,
              existing_run_id: str | None = None,
              base_url: str | None = None, protocol: str | None = None,
              reasoning_effort: str | None = None,
              progress_callback=None) -> dict[str, Any]:
    model = model or default_model_for_provider(provider_name)
    provider = provider_from_name(
        provider_name, base_url=base_url, protocol=protocol,
        reasoning_effort=reasoning_effort,
    )
    run_id = existing_run_id or create_run(task_type, mode, provider.name, model, str(context.get("scope", "")))
    try:
        working_context = dict(context)
        output = {}
        execution_trace: list[dict[str, Any]] = []
        _emit_agent_event(progress_callback, {"stage": "intent", "title": "开始处理", "detail": f"任务类型：{task_type}", "status": "running", "run_id": run_id})
        for tool_round in range(3):
            event = {
                "stage": "model",
                "title": "模型分析",
                "detail": f"第 {tool_round + 1} 轮：生成候选结论或工具请求",
                "status": "running", "run_id": run_id,
                "item_id": stable_id("item", f"{run_id}|model|{tool_round + 1}"),
            }
            execution_trace.append(dict(event))
            _emit_agent_event(progress_callback, event)
            output = provider.propose(task_type, working_context, model)
            execution_trace[-1]["status"] = "completed"
            _emit_agent_event(progress_callback, {**execution_trace[-1], "status": "completed"})
            calls = output.get("tool_calls", []) if isinstance(output, dict) else []
            if not calls:
                break
            if tool_round == 2:
                raise ValueError("Agent 工具调用超过三轮上限")
            tool_results = []
            for call in calls:
                if not isinstance(call, dict):
                    raise ValueError("Agent tool_calls 必须是对象数组")
                tool_name = str(call.get("name", "")).strip()
                if tool_name in {"publish_change", "rollback_change", "export_database_release", "merge_pair_evidence"}:
                    raise PermissionError(f"工具调用必须经过独立审核页面：{tool_name}")
                arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                tool_event = {
                    "stage": "tool",
                    "title": "调用工具",
                    "detail": f"{tool_name}（第 {tool_round + 1} 轮）",
                    "status": "running", "run_id": run_id,
                    "item_id": stable_id("item", f"{run_id}|tool|{tool_round + 1}|{len(tool_results)}|{tool_name}"),
                    "tool_name": tool_name,
                }
                execution_trace.append(tool_event)
                _emit_agent_event(progress_callback, tool_event)
                try:
                    tool_result = execute_agent_tool(tool_name, arguments, run_id)
                except Exception as exc:
                    execution_trace[-1].update({"detail": f"{tool_name}：{exc}", "status": "failed"})
                    _emit_agent_event(progress_callback, {**execution_trace[-1], "run_id": run_id})
                    raise
                data = tool_result.get("data") if isinstance(tool_result, dict) else None
                if isinstance(data, dict):
                    summary = ", ".join(
                        f"{key}={len(value) if isinstance(value, list) else value}"
                        for key, value in data.items()
                        if key in {"records", "observations", "proposals", "candidates", "evidence", "status"}
                    )
                elif isinstance(data, list):
                    summary = f"返回 {len(data)} 项"
                else:
                    summary = "已返回结构化结果"
                execution_trace[-1].update({
                    "detail": f"{tool_name}：{summary or '已返回结构化结果'}",
                    "status": "needs_review" if tool_result.get("requires_review") else "completed",
                })
                _emit_agent_event(progress_callback, {**execution_trace[-1], "run_id": run_id})
                tool_results.append(tool_result)
            working_context["tool_results"] = tool_results
        output["run_id"] = run_id
        output["execution_trace"] = execution_trace
        if provider.last_reasoning_summary:
            # This is the provider's opt-in summary, never hidden reasoning
            # tokens. It gives the GUI an auditable explanation of the model
            # pass while keeping the raw chain of thought private.
            output["reasoning_summary"] = provider.last_reasoning_summary[:4000]
            execution_trace.append({
                "stage": "reasoning", "title": "思考摘要",
                "detail": provider.last_reasoning_summary[:1200], "status": "completed",
            })
            _emit_agent_event(progress_callback, {**execution_trace[-1], "run_id": run_id})
        _emit_agent_event(progress_callback, {"stage": "saving", "title": "保存候选", "detail": "正在保存字段提案和评分建议", "status": "running", "run_id": run_id})
        _fill_missing_proposal_entities(output, context)
        _fill_missing_label_entities(output, context)
        output["proposal_ids"] = save_agent_proposals(output, run_id)
        label_ids, label_warnings = save_agent_label_suggestions(output, run_id, context)
        output["label_assignment_ids"] = label_ids
        if label_warnings:
            output["label_persistence_warnings"] = label_warnings
        new_label_ids, new_label_warnings = save_agent_new_label_proposals(output, run_id, context)
        output["new_label_proposal_ids"] = new_label_ids
        if new_label_warnings:
            output["new_label_persistence_warnings"] = new_label_warnings
        score_ids, score_warnings = save_agent_score_suggestions(output, run_id, context)
        output["score_proposal_ids"] = score_ids
        if score_warnings:
            output["score_persistence_warnings"] = score_warnings
            execution_trace.append({
                "stage": "score", "title": "保存评分候选",
                "detail": "；".join(score_warnings), "status": "needs_review",
            })
        elif score_ids:
            execution_trace.append({
                "stage": "score", "title": "保存评分候选",
                "detail": f"已保存 {len(score_ids)} 条六维评分候选，等待人工确认",
                "status": "needs_review",
            })
        if mode == "direct_write" and output["proposal_ids"]:
            # Direct-write mode still requires an existing formal observation.
            # A model must not be able to create a new record merely by
            # inventing an entity_id in its JSON response.
            entity_ids = {
                str(item.get("entity_id", "")).strip()
                for item in output.get("proposals", [])
                if str(item.get("entity_id", "")).strip()
            }
            conn = connect()
            existing_ids = {
                str(row[0]) for row in conn.execute(
                    "SELECT observation_id FROM observations WHERE observation_id IN ({})".format(
                        ",".join("?" for _ in entity_ids) or "''"
                    ),
                    tuple(entity_ids),
                ).fetchall()
            } if entity_ids else set()
            conn.close()
            missing_entities = sorted(entity_ids - existing_ids)
            if missing_entities:
                raise PermissionError(
                    "直接写入只能修改已存在的正式 observation；缺少："
                    + ", ".join(missing_entities[:5])
                )
            published_ids = publish_proposals(
                run_id,
                output.get("proposals", []),
                f"agent:{provider.name}",
                "用户主动启用 direct_write 模式",
            )
            mark_proposals_published(run_id, published_ids)
            output["published_proposal_ids"] = published_ids
        finish_run(run_id, "completed", output)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "任务完成", "detail": f"已生成 {len(output.get('proposal_ids', []))} 条字段提案", "status": "completed", "run_id": run_id})
        return output
    except Exception as exc:
        finish_run(run_id, "failed", error=str(exc))
        _emit_agent_event(progress_callback, {"stage": "failed", "title": "任务失败", "detail": str(exc), "status": "failed", "run_id": run_id})
        raise

def _document_retry_split_enabled() -> bool:
    """Whether operators explicitly want timeout retries on smaller blocks."""
    value = str(os.getenv("TCR_PMHC_AGENT_RETRY_SPLIT", "0")).strip().lower()
    return value in {"1", "true", "yes", "on"}

def _chunk_document_evidence(evidence: list[dict[str, Any]], max_chars: int) -> list[list[dict[str, Any]]]:
    """Split evidence by quote size without losing IDs or locators."""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_chars = 0
    for item in evidence or []:
        if not isinstance(item, dict):
            continue
        item_chars = max(1, len(str(item.get("quote") or "")))
        if current and current_chars + item_chars > max_chars:
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(item)
        current_chars += item_chars
    if current:
        chunks.append(current)
    return chunks

def _split_evidence_chunk_for_retry(chunk: list[dict[str, Any]], min_chars: int = 1500) -> list[list[dict[str, Any]]]:
    """Make smaller retry blocks, including when one evidence item is long.

    Page evidence is normally capped at 8,000 characters.  Splitting only by
    item count therefore left a single long page as an un-retryable timeout.
    Retry segments retain the original evidence ID and add a precise locator
    suffix, so every returned field still points to the saved source record.
    """
    if len(chunk) > 1:
        midpoint = max(1, len(chunk) // 2)
        return [chunk[:midpoint], chunk[midpoint:]]
    if not chunk or not isinstance(chunk[0], dict):
        return []
    item = chunk[0]
    quote = str(item.get("quote") or "")
    if len(quote) <= min_chars:
        return []
    midpoint = max(min_chars, len(quote) // 2)
    # Prefer a paragraph/sentence boundary near the midpoint so a retry does
    # not split a locator or a table row in the middle when avoidable.
    boundary = max(quote.rfind("\n", min_chars, midpoint), quote.rfind("。", min_chars, midpoint))
    if boundary < min_chars:
        boundary = midpoint
    parts = [quote[:boundary], quote[boundary:]]
    result: list[list[dict[str, Any]]] = []
    for index, part in enumerate(parts, start=1):
        if not part.strip():
            continue
        copied = dict(item)
        copied["quote"] = part
        copied["locator"] = f"{item.get('locator', 'document')}; retry segment {index}/2"
        copied["_retry_depth"] = int(item.get("_retry_depth") or 0) + 1
        result.append([copied])
    return result

def _compact_ai_peptide_extraction(evidence: list[dict[str, Any]], study_id: str,
                                   source_reference: str, run_id: str,
                                   provider_name: str, model: str | None,
                                   base_url: str | None, protocol: str | None,
                                   reasoning_effort: str | None,
                                   conversation_id: str = "",
                                   progress_callback: Any | None = None,
                                   pause_callback: Any | None = None,
                                   cancel_callback: Any | None = None,
                                   resumed_from_evidence: bool = False) -> dict[str, Any]:
    """Use AI for semantic enrichment through small, independent requests.

    The local result remains the safety net.  A provider timeout therefore
    cannot erase usable sequence/evidence candidates or force five retries of
    the same oversized request.
    """
    local_result = _local_peptide_extraction(evidence, study_id, source_reference, run_id)
    # Build candidate-specific bundles from the complete saved evidence. The
    # bundle contains the sequence occurrence plus distant source-origin
    # passages, so classification is not limited to one nearby sentence.
    candidates = _peptide_ai_candidates(local_result, evidence=evidence)
    groups = _peptide_ai_groups(candidates, max_items=4, max_chars=7200)
    paper_context = _peptide_global_origin_context(evidence, 3000)
    if not groups:
        local_result["model_used"] = False
        local_result["model_groups"] = 0
        return local_result

    checkpoint_groups: dict[str, dict[str, Any]] = {}
    if resumed_from_evidence and run_id:
        conn = connect()
        row = conn.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
        conn.close()
        try:
            payload = json.loads(str(row[0] or "{}")) if row else {}
            checkpoint = payload.get("_compact_peptide_checkpoint", {})
            for item in checkpoint.get("completed_groups", []) if isinstance(checkpoint, dict) else []:
                if isinstance(item, dict) and str(item.get("key") or "") and isinstance(item.get("result"), dict):
                    checkpoint_groups[str(item["key"])] = item["result"]
        except (TypeError, ValueError, json.JSONDecodeError):
            checkpoint_groups = {}

    model_results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    paused = False
    for index, group in enumerate(groups, start=1):
        group_key = "|".join(str(item.get("entity_id") or "") for item in group)
        if group_key in checkpoint_groups:
            model_results.append(checkpoint_groups[group_key])
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": f"AI 肽信息组 {index}/{len(groups)}",
                "detail": "已从检查点恢复，跳过已完成请求。", "status": "completed", "run_id": run_id,
            })
            continue
        if callable(cancel_callback) and cancel_callback():
            paused = True
            failures.append({"group": index, "entity_ids": [item.get("entity_id") for item in group], "error": "用户请求停止"})
            break
        if callable(pause_callback) and pause_callback():
            paused = True
            failures.append({"group": index, "entity_ids": [item.get("entity_id") for item in group], "error": "用户请求暂停"})
            break
        _emit_agent_event(progress_callback, {
            "stage": "model", "title": f"AI 肽信息组 {index}/{len(groups)}",
            "detail": f"提交 {len(group)} 条肽的直接出现证据和全文来源证据；一次请求完成语义补充。",
            "status": "running", "run_id": run_id,
        })
        group_evidence: list[dict[str, Any]] = []
        seen_group_evidence: set[str] = set()
        for candidate in group:
            bundle = candidate.get("evidence_bundle") if isinstance(candidate, dict) else None
            if not isinstance(bundle, list):
                bundle = []
            for source_item in bundle:
                if not isinstance(source_item, dict):
                    continue
                evidence_id = str(source_item.get("evidence_id") or "").strip()
                if not evidence_id or evidence_id in seen_group_evidence:
                    continue
                group_evidence.append({
                    "evidence_id": evidence_id,
                    "locator": str(source_item.get("locator") or ""),
                    "quote": str(source_item.get("quote") or ""),
                })
                seen_group_evidence.add(evidence_id)
        context = {
            "scope": study_id, "study_id": study_id, "data_profile": "peptide_observation",
            "source_reference": source_reference, "peptide_extraction_only": True,
            "compact_peptide_group": True, "peptide_candidates": group,
            "paper_context": paper_context,
            "known_peptide_entities": [str(item.get("entity_id") or "") for item in group],
            "evidence": group_evidence,
            "instructions": (
                "请根据 peptide_candidates、每条肽的 evidence_bundle 及全文来源证据 paper_context 返回 JSON。"
                "先综合同一篇论文中分散的摘要、方法、结果、讨论、表格和补充材料证据，再判断来源；"
                "不能只根据序列附近的一句话分类。每个候选保留给定 entity_id。"
                "补充 peptide_type、research_use、study_purpose、information_confidence、"
                "provisional_class、classification_basis、classification_confidence、"
                "classification_quote、classification_locator、assay、assay_method、experiment、"
                "binding_outcome_as_reported、immunogenicity_result、source_gene、source_protein、"
                "mutation、mutation_type、mutation_evidence_scope、mutation_evidence_ids、mutation_locator、"
                "mutation_quote、mutation_rationale、mhc_allele、original_origin_text 等论文明确支持的字段。"
                "mutation_evidence_scope 只能是 per_peptide、group_level 或 unstated："
                "只有原文把某个突变逐条绑定到本肽时用 per_peptide，并给出本肽专属的 mutation_evidence_ids/locator/quote；"
                "若一段来源描述整组覆盖多个肽，用 group_level，绝不能拆成逐条对应；"
                "有突变词但未说明对应关系用 unstated。缺少逐条证据时不得写 per_peptide。没有证据就省略。"
                "来源分类只能是 point_mutation、frameshift_mutation、protein_specific_modification、"
                "noncoding_region_encoded、canonical_protein_derived 或 unclassified；通用肿瘤抗原/新抗原名称不能分类。"
                "每个字段都必须引用给定 evidence_id 和 locator。不要输出标签、评分、工具调用或全文总结。"
                "优先使用 peptide_records 和 experimental_observations 结构化数组，proposals 可为空。"
            ),
        }
        try:
            # This bounded semantic enrichment request still goes through the
            # shared AgentRuntime.  The fixed stage exposes no tools and is
            # limited to one JSON turn, so it keeps the compact context while
            # preserving the normal Harness lifecycle, callbacks, transcript,
            # and provider protocol handling.
            group_protocol = str(protocol or "auto").strip().lower()
            if (
                str(provider_name or "").strip().lower() in {"codebestie", "code bestie"}
                and group_protocol == "auto"
            ):
                group_protocol = "chat_completions"
            context["instruction"] = (
                "You extract peptide fields from supplied paper evidence. First reconcile the direct "
                "sequence evidence with the paper-wide origin excerpts in paper_context; do not classify "
                "from the sequence-neighbor excerpt alone. Return JSON only with "
                "peptide_records. Keep every given entity_id and peptide_sequence. Add only fields "
                "directly supported by the supplied evidence: peptide_type, research_use, "
                "study_purpose, information_confidence, provisional_class, classification_basis, "
                "source_gene, source_protein, mutation, mutation_type, mhc_allele, assay, experiment, "
                "binding_outcome_as_reported, immunogenicity_result, evidence_ids, locator, quote, "
                "rationale. Omit unsupported fields. provisional_class must be one of "
                "point_mutation, frameshift_mutation, protein_specific_modification, "
                "noncoding_region_encoded, canonical_protein_derived, or unclassified. "
                "For mutation origin also emit mutation_evidence_scope (per_peptide | group_level | "
                "unstated) with its own mutation_evidence_ids, mutation_locator, mutation_quote and "
                "mutation_rationale. Use per_peptide ONLY when the text explicitly binds a specific "
                "mutation to THIS peptide and you can cite a row- or sentence-level locator; a shared "
                "statement such as 'these five peptides derive from recurrent frameshift mutations' "
                "is group_level and must NOT be split into per-peptide mappings. unstated means a "
                "mutation word appears but no mapping is given. Never copy classification evidence "
                "into the mutation triad to invent a mapping. "
                "Use only supplied evidence IDs and locators; classification_quote must quote the "
                "specific supplied passage that supports the class. If no supplied passage explicitly "
                "distinguishes the origin, use unclassified rather than guessing. Do not call tools, add labels, "
                "scores, or a paper summary. Keep the JSON concise."
            )
            result = run_agent(
                "extract_candidate_fields", context, mode="candidate",
                provider_name=provider_name, model=model,
                existing_run_id=run_id, base_url=base_url, protocol=group_protocol,
                reasoning_effort=reasoning_effort,
                progress_callback=progress_callback, allow_runtime_tools=False,
                persist_result=False, pause_callback=pause_callback,
                cancel_callback=cancel_callback, document_mode=False,
                tool_schemas_override=[], max_tool_rounds=1,
                defer_finish=True,
            )
            result_status = str(result.get("status") or "").strip().lower() if isinstance(result, dict) else ""
            if result_status in {"paused", "cancelled"} or bool(result.get("auto_paused")):
                paused = True
                failures.append({
                    "group": index,
                    "entity_ids": [item.get("entity_id") for item in group],
                    "error": str(result.get("message") or ("用户已停止" if result_status == "cancelled" else "用户已暂停")),
                    "cancelled": result_status == "cancelled",
                })
                break
            # Models sometimes regenerate an entity ID. Reattach each record
            # to the deterministic local candidate by exact sequence before
            # expanding records into auditable field proposals.
            entity_by_sequence = {
                str(item.get("sequence") or item.get("peptide_sequence") or "").strip().upper():
                str(item.get("entity_id") or "").strip()
                for item in group if isinstance(item, dict)
            }
            for record in result.get("peptide_records", []) if isinstance(result.get("peptide_records"), list) else []:
                if not isinstance(record, dict):
                    continue
                sequence = str(record.get("peptide_sequence") or record.get("peptide") or "").strip().upper()
                if sequence in entity_by_sequence:
                    record["entity_id"] = entity_by_sequence[sequence]
            result = _normalise_agent_output(result)
            if not isinstance(result, dict):
                raise RuntimeError("AI 肽信息组未返回结构化结果")
            _fill_missing_proposal_entities(result, context)
            model_results.append(result)
            checkpoint_groups[group_key] = result
            save_extraction_checkpoint(run_id, {
                "completed_groups": [
                    {"key": key, "entity_ids": key.split("|"), "result": value}
                    for key, value in checkpoint_groups.items()
                ],
                "total_groups": len(groups), "completed_groups_count": len(checkpoint_groups),
                "phase": "compact_peptide_enrichment",
            }, checkpoint_key="_compact_peptide_checkpoint")
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": f"AI 肽信息组 {index}/{len(groups)} 完成",
                "detail": f"已返回 {len(result.get('proposals', []))} 条字段候选；已保存检查点。",
                "status": "completed", "run_id": run_id,
            })
        except ModelRequestPaused:
            paused = True
            cancelled = callable(cancel_callback) and cancel_callback()
            failures.append({
                "group": index,
                "entity_ids": [item.get("entity_id") for item in group],
                "error": "用户请求停止" if cancelled else "用户请求暂停",
                "cancelled": bool(cancelled),
            })
            break
        except Exception as exc:
            failure = {"group": index, "entity_ids": [item.get("entity_id") for item in group], "error": str(exc)[:2000]}
            failures.append(failure)
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": f"AI 肽信息组 {index} 未完成",
                "detail": f"保留本地候选并继续处理：{str(exc)[:500]}",
                "status": "needs_review", "run_id": run_id,
            })
            # A timeout may leave the SDK request in flight. Do not submit a
            # second request into the same client lock; local evidence remains
            # usable and the user can resume later.
            if _is_inflight_model_error(exc):
                paused = True
                break
            if _is_model_timeout_error(exc) or _is_retryable_model_error(exc):
                break

    merged = _merge_chunk_results([local_result] + model_results, failures, run_id)
    merged = _normalise_agent_output(merged)
    # ``local_extraction`` means local-only mode in the desktop wording. The
    # normal path is hybrid: local rules locate sequences and AI enriches them.
    merged["local_extraction"] = not bool(model_results)
    merged["hybrid_extraction"] = bool(model_results)
    merged["model_used"] = bool(model_results)
    merged["model_groups"] = len(groups)
    merged["model_completed_groups"] = len(model_results)
    merged["model_group_failures"] = failures
    cancelled = bool(
        callable(cancel_callback) and cancel_callback()
    ) or any(bool(item.get("cancelled")) for item in failures if isinstance(item, dict))
    merged["auto_paused"] = bool(paused and not cancelled)
    merged["cancelled"] = cancelled
    merged["status"] = "cancelled" if cancelled else ("paused" if paused else ("needs_review" if failures else "candidate"))
    merged["needs_review"] = True
    merged["source_reference"] = source_reference
    merged["message"] = (
        f"AI 已完成 {len(model_results)}/{len(groups)} 组肽信息语义补充；"
        f"本地序列和原文证据已保留" + (
            "，用户已停止，未完成组可继续执行。" if cancelled else
            "，未完成组可继续执行。" if failures else "。"
        )
    )
    return merged

def _run_document_agent_extraction(evidence: list[dict[str, Any]], study_id: str,
                                   source_reference: str, resolved_reference: str,
                                   run_id: str, provider_name: str, model: str | None,
                                   base_url: str | None, protocol: str | None,
                                   reasoning_effort: str | None,
                                   profile: dict[str, Any],
                                   conversation_id: str = "",
                                   progress_callback: Any | None = None,
                                   pause_callback: Any | None = None,
                                   cancel_callback: Any | None = None) -> dict[str, Any]:
    """Run one resumable Agent session that reads the paper through tools."""
    register_document_agent_session(run_id, resolved_reference, study_id)
    evidence_catalog = [
        {"evidence_id": str(item.get("evidence_id") or ""),
         "locator": str(item.get("locator") or "")}
        for item in evidence if isinstance(item, dict)
    ]
    fields = (
        "peptide, peptide_sequence, peptide_length, peptide_type, research_use, study_purpose, "
        "information_confidence, peptide_variant, wild_type_peptide, source_gene, source_protein, "
        "source_transcript, mutation, mutation_type, noncoding_region, "
        "post_translational_modification, mutation_evidence_scope, mutation_evidence_ids, "
        "mutation_locator, mutation_quote, mutation_rationale, "
        "provisional_class, classification_basis, "
        "classification_confidence, classification_locator, classification_quote, "
        "classification_rationale, mhc_class, mhc_allele, assay, assay_method, experiment, "
        "binding_outcome_as_reported, binding_affinity, immunogenicity_result, functional_result, "
        "cytotoxicity_result, evidence_tags"
    )
    context = {
        "scope": study_id, "study_id": study_id, "data_profile": str(profile.get("key") or "peptide_observation"),
        "source_reference": source_reference, "document_path": resolved_reference,
        "document_session_id": run_id, "evidence_catalog": evidence_catalog,
        "conversation_id": str(conversation_id or ""),
        "peptide_extraction_only": True,
        "instructions": (
            "这是一个完整论文 Agent 会话。请先调用 open_document，然后根据需要调用 read_document 和 search_document，"
            "逐步读取研究目的、摘要、方法、结果、讨论、表格和补充材料。不要把全文一次性复制到回复中。"
            f"最终只返回证据支持的肽及相关字段：{fields}。"
            "每条 proposal 必须包含 entity_id、field_name、proposed_value、evidence_ids、locator 和 rationale。"
            "每个字段都必须引用读取工具返回的 evidence_id 和精确 locator；没有证据就省略。"
            "突变来源必须标明 mutation_evidence_scope：per_peptide（原文逐条把突变绑定到本肽）、"
            "group_level（一段描述整组覆盖多个肽）、unstated（有突变词但未说明对应关系），"
            "并给出本肽专属的 mutation_evidence_ids/locator/quote/rationale。"
            "整组来源描述不得拆成逐条对应；缺少逐条证据时不得写 per_peptide。"
            "缺少 TCR 或 MHC 时仍保留肽观察。完成必要读取后再返回最终 JSON，不要输出工具调用之外的长篇总结。"
        ),
        "harness_state": {"phase": "document_reading", "completed_steps": 0, "total_steps": 0},
    }
    result = run_agent(
        task_type="extract_candidate_fields", context=context, mode="candidate",
        provider_name=provider_name, model=model, base_url=base_url, protocol=protocol,
        existing_run_id=run_id, reasoning_effort=reasoning_effort,
        progress_callback=progress_callback, allow_runtime_tools=True,
        persist_result=False, pause_callback=pause_callback, cancel_callback=cancel_callback,
        document_mode=True, tool_schemas_override=_document_agent_tool_schemas(),
        max_tool_rounds=12,
    )
    if not isinstance(result, dict):
        raise RuntimeError("论文 Agent 会话未返回结构化结果")
    result["run_id"] = str(result.get("run_id") or run_id)
    _fill_missing_proposal_entities(result, context)
    result["document_agent_session"] = True
    result["model_used"] = True
    result["local_extraction"] = False
    result["hybrid_extraction"] = False
    result["model_chunked"] = False
    result["model_chunk_count"] = 0
    result["model_completed_chunk_count"] = 0
    result["model_chunk_failures"] = []
    if str(result.get("status") or "").lower() == "paused":
        result["message"] = (
            "论文 Agent 会话已暂停；已保存消息和读取证据，"
            + str(result.get("message") or "可继续执行。")
        )
    else:
        result["message"] = "论文 Agent 已通过文件读取工具完成会话式分析；字段候选等待人工审核。"
    return result

def record_model_usage(run_id: str, provider: str, model: str, usage: dict[str, Any],
                       *, route: str = "manual", conversation_id: str = "",
                       tokens_estimated: bool = False, note: str = "",
                       metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Persist one model turn's token usage and estimated cost."""
    from general_agent import model_router
    usage = dict(usage or {})
    cost = model_router.estimate_cost(usage, model)
    row = {
        "usage_id": stable_id("usage", f"{run_id}|{model}|{time.time_ns()}"),
        "run_id": str(run_id or ""),
        "conversation_id": str(conversation_id or ""),
        "provider": str(provider or ""),
        "model": str(model or ""),
        "route": str(route or "manual"),
        "input_tokens": int(usage.get("input_tokens", 0) or 0),
        "output_tokens": int(usage.get("output_tokens", 0) or 0),
        "total_tokens": int(usage.get("total_tokens", 0) or 0),
        "cached_tokens": int(usage.get("cached_tokens", 0) or 0),
        "estimated_cost": float(cost.get("estimated_cost", 0) or 0),
        "currency": str(cost.get("currency") or "CNY"),
        "tokens_estimated": int(bool(tokens_estimated)),
        "note": str(note or cost.get("note") or ""),
        "created_at": utc_now(),
    }
    conn = connect()
    conn.execute(
        """INSERT INTO model_usage(usage_id,run_id,conversation_id,provider,model,route,
               input_tokens,output_tokens,total_tokens,cached_tokens,estimated_cost,currency,
               tokens_estimated,note,created_at,metadata_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row["usage_id"], row["run_id"], row["conversation_id"], row["provider"],
            row["model"], row["route"], row["input_tokens"], row["output_tokens"],
            row["total_tokens"], row["cached_tokens"], row["estimated_cost"], row["currency"],
            row["tokens_estimated"], row["note"], row["created_at"],
            json.dumps(metadata or {}, ensure_ascii=False, default=str),
        ),
    )
    conn.commit()
    return row

def list_model_usage(limit: int = 50, run_id: str = "") -> list[dict[str, Any]]:
    conn = connect()
    if str(run_id or "").strip():
        rows = conn.execute(
            "SELECT * FROM model_usage WHERE run_id=? ORDER BY created_at DESC LIMIT ?",
            (str(run_id), max(1, min(int(limit or 50), 500))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM model_usage ORDER BY created_at DESC LIMIT ?",
            (max(1, min(int(limit or 50), 500)),),
        ).fetchall()
    return [dict(row) for row in rows]

def model_usage_summary(run_id: str = "") -> dict[str, Any]:
    conn = connect()
    where = "WHERE run_id=?" if str(run_id or "").strip() else ""
    params = (str(run_id),) if where else ()
    row = conn.execute(
        f"""SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens),0) AS input_tokens,
                   COALESCE(SUM(output_tokens),0) AS output_tokens,
                   COALESCE(SUM(total_tokens),0) AS total_tokens,
                   COALESCE(SUM(estimated_cost),0) AS estimated_cost
            FROM model_usage {where}""",
        params,
    ).fetchone()
    result = dict(row) if row else {}
    result.setdefault("calls", 0)
    result.setdefault("input_tokens", 0)
    result.setdefault("output_tokens", 0)
    result.setdefault("total_tokens", 0)
    result.setdefault("estimated_cost", 0)
    result["currency"] = "CNY"
    result["note"] = "单价为可配置的估算值，非账单"
    return result

def get_agent_tool_schemas() -> list[dict[str, Any]]:
    """Return the explicit tool contracts for a provider or UI integration."""
    from agent_tools import build_default_registry
    return build_default_registry().schemas()

def recover_stale_tasks(stale_after_seconds: int = 900,
                        actor: str = "system") -> list[dict[str, Any]]:
    """Mark tasks left running by a closed process as safely retryable.

    Only tasks whose heartbeat is older than the threshold are changed.  An
    active worker keeps the heartbeat fresh through the same progress callback
    used by the GUI, so opening the queue cannot interrupt live work.
    """
    threshold = max(60, int(stale_after_seconds or 900))
    now = utc_now()
    conn = connect()
    rows = conn.execute(
        "SELECT task_id,updated_at,heartbeat_at FROM agent_tasks WHERE status='running'"
    ).fetchall()
    recovered: list[dict[str, Any]] = []
    for row in rows:
        timestamp = str(row["heartbeat_at"] or row["updated_at"] or "")
        try:
            marked_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if marked_at.tzinfo is None:
                marked_at = marked_at.replace(tzinfo=timezone.utc)
            age_seconds = max(0, int((datetime.now(timezone.utc) - marked_at).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            age_seconds = threshold
        if age_seconds < threshold:
            continue
        message = (
            f"任务在 {age_seconds} 秒前失去心跳，推测程序关闭或系统中断；"
            f"已由{actor or '系统'}标记为失败，可从未完成论文继续重试。"
        )
        payload = {
            "event": "interrupted", "stage": "recovery", "title": "检测到中断",
            "detail": message, "status": "failed", "task_id": str(row["task_id"]),
            "timestamp": now, "age_seconds": age_seconds,
        }
        cursor = conn.execute(
            "UPDATE agent_tasks SET status='failed',error=?,finished_at=?,updated_at=?,"
            "progress_json=?,current_stage=?,heartbeat_at=? WHERE task_id=? AND status='running'",
            (message, now, now, json.dumps(payload, ensure_ascii=False),
             "recovery · 检测到中断", now, str(row["task_id"])),
        )
        if cursor.rowcount == 1:
            recovered.append({"task_id": str(row["task_id"]), "status": "failed", "error": message})
    conn.commit()
    conn.close()
    return recovered

def recover_interrupted_task(task_id: str, stale_after_seconds: int = 900,
                             actor: str = "gui_user") -> dict[str, Any]:
    """Mark a genuinely stale running task as failed so it can be retried.

    A task is claimed before network/model work starts. If the process exits,
    the claim remains in SQLite and would otherwise be impossible to resume.
    The age check prevents a second worker from being started while the
    original task is still active.
    """
    task_key = str(task_id or "").strip()
    if not task_key:
        raise ValueError("任务编号不能为空")
    threshold = max(60, int(stale_after_seconds))
    conn = connect()
    row = conn.execute("SELECT * FROM agent_tasks WHERE task_id=?", (task_key,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown task: {task_key}")
    if str(row["status"] or "") != "running":
        conn.close()
        raise ValueError(f"任务当前状态为 {row['status']}，不需要恢复")
    updated_at = str(row["updated_at"] or row["created_at"] or "")
    try:
        marked_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if marked_at.tzinfo is None:
            marked_at = marked_at.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((datetime.now(timezone.utc) - marked_at).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        age_seconds = threshold
    if age_seconds < threshold:
        conn.close()
        raise ValueError(f"任务最近仍有运行记录（约 {age_seconds} 秒前），请稍后再判断是否中断")
    message = f"任务运行状态已超过 {threshold} 秒未更新，按中断处理；操作者：{actor or 'gui_user'}"
    now = utc_now()
    payload = {
        "event": "interrupted", "stage": "recovery", "title": "人工确认中断",
        "detail": message, "status": "failed", "task_id": task_key,
        "timestamp": now, "age_seconds": age_seconds,
    }
    cursor = conn.execute(
        "UPDATE agent_tasks SET status='failed',error=?,finished_at=?,updated_at=?,"
        "progress_json=?,current_stage=?,heartbeat_at=? "
        "WHERE task_id=? AND status='running'",
        (message, now, now, json.dumps(payload, ensure_ascii=False),
         "recovery · 人工确认中断", now, task_key),
    )
    conn.commit()
    conn.close()
    if cursor.rowcount != 1:
        raise ValueError("任务状态刚刚发生变化，请刷新队列")
    return {
        "task_id": task_key, "status": "failed", "age_seconds": age_seconds,
        "error": message, "recoverable": True,
    }
