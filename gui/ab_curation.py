"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_curation. Import through gui.agent_backend for stability.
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
    from .ab_core import ACTIVE_RECORD_SQL, ACTIVE_RECORD_STATUS, DB, EVIDENCE_TAGS, IMPORT_ALIASES, LABEL_REVIEW_STATUSES, LITERATURE_FIELD_STATUS_LABELS, LITERATURE_LABEL_NAMESPACES, LITERATURE_TOPIC_PRESETS, MUTATION_MAPPING_ALLOWED_SCOPES, PEPTIDE_CLASSIFICATION_CLASSES, PUBLISHABLE_FIELDS, SCORE_FIELDS, SOURCE_TYPES, SUPERSEDED_RECORD_STATUS, _LITERATURE_PROGRESS_DEFAULTS, _PEPTIDE_ORIGIN_MARKERS, _cleanup_literature_cache, _log_swallowed, canonical_label_key, connect, stable_id, utc_now
else:  # pragma: no cover - top-level module import
    from ab_core import ACTIVE_RECORD_SQL, ACTIVE_RECORD_STATUS, DB, EVIDENCE_TAGS, IMPORT_ALIASES, LABEL_REVIEW_STATUSES, LITERATURE_FIELD_STATUS_LABELS, LITERATURE_LABEL_NAMESPACES, LITERATURE_TOPIC_PRESETS, MUTATION_MAPPING_ALLOWED_SCOPES, PEPTIDE_CLASSIFICATION_CLASSES, PUBLISHABLE_FIELDS, SCORE_FIELDS, SOURCE_TYPES, SUPERSEDED_RECORD_STATUS, _LITERATURE_PROGRESS_DEFAULTS, _PEPTIDE_ORIGIN_MARKERS, _cleanup_literature_cache, _log_swallowed, canonical_label_key, connect, stable_id, utc_now

if __package__:
    from .ab_documents import _decode_json_string_list, _document_agent_session, _execute_plan_step, _header_token, _literature_search_progress, _literature_sources, _mutation_mapping_scope_of, _mutation_mapping_triad_of, _normalise_plan_steps, _normalise_sequence, _parse_edited_plan_text, _plan_step_route, _save_literature_search_progress, check_plan_pause, count_local_records, download_literature_candidates, evidence_backed_peptide_origin_classification, extract_candidate_fields_from_document, filter_unprocessed_literature_items, get_execution_plan, get_literature_processing_states, get_pair_group, infer_local_route, list_plan_steps, save_execution_plan, save_literature_search, search_all_records, search_crossref_articles, search_europepmc_articles, search_openalex_articles, search_pubmed_articles, suggest_literature_labels, update_plan_step
else:  # pragma: no cover - top-level module import
    from ab_documents import _decode_json_string_list, _document_agent_session, _execute_plan_step, _header_token, _literature_search_progress, _literature_sources, _mutation_mapping_scope_of, _mutation_mapping_triad_of, _normalise_plan_steps, _normalise_sequence, _parse_edited_plan_text, _plan_step_route, _save_literature_search_progress, check_plan_pause, count_local_records, download_literature_candidates, evidence_backed_peptide_origin_classification, extract_candidate_fields_from_document, filter_unprocessed_literature_items, get_execution_plan, get_literature_processing_states, get_pair_group, infer_local_route, list_plan_steps, save_execution_plan, save_literature_search, search_all_records, search_crossref_articles, search_europepmc_articles, search_openalex_articles, search_pubmed_articles, suggest_literature_labels, update_plan_step

if __package__:
    from .ab_literature import PlanCancelled, PlanPaused, _attach_peptide_origin_classifier, _emit_agent_event, _normalise_antigen_class, _normalise_antigen_evidence_tags, _normalise_fulltext_urls, _parse_execution_plan, _read_plan_context, _validate_execution_plan, create_run, download_literature_candidate, finish_run, list_literature_candidates, literature_processing_profile, provider_from_name, save_plan_steps, search_literature_observation_page, search_records, update_execution_plan
else:  # pragma: no cover - top-level module import
    from ab_literature import PlanCancelled, PlanPaused, _attach_peptide_origin_classifier, _emit_agent_event, _normalise_antigen_class, _normalise_antigen_evidence_tags, _normalise_fulltext_urls, _parse_execution_plan, _read_plan_context, _validate_execution_plan, create_run, download_literature_candidate, finish_run, list_literature_candidates, literature_processing_profile, provider_from_name, save_plan_steps, search_literature_observation_page, search_records, update_execution_plan

if __package__:
    from .ab_modelio import ModelRequestPaused, OpenAIProvider, _classification_fields, _normalise_extraction_status, _peptide_evidence_excerpt, _peptide_origin_agent_material, _peptide_origin_evidence, default_model_for_provider, fetch_article_fulltext, literature_data_profile, pubmed_abstract_url, save_evidence, save_score_proposal, suggest_literature_labels_from_text
else:  # pragma: no cover - top-level module import
    from ab_modelio import ModelRequestPaused, OpenAIProvider, _classification_fields, _normalise_extraction_status, _peptide_evidence_excerpt, _peptide_origin_agent_material, _peptide_origin_evidence, default_model_for_provider, fetch_article_fulltext, literature_data_profile, pubmed_abstract_url, save_evidence, save_score_proposal, suggest_literature_labels_from_text

def simplify_literature_query(topic: str) -> str:
    """Expand a topic into a reproducible query while preserving its intent.

    Earlier versions unconditionally prepended a TCR clause, so "肿瘤抗原肽"
    became a TCR-plus-cancer query and dropped the peptide constraint.  Only
    add a clause when the user actually named that concept.
    """
    value = str(topic or "").strip()
    if not value:
        return LITERATURE_TOPIC_PRESETS["peptide_tumor"]
    lowered = value.lower()
    compact = re.sub(r"[\s，。！？、,:：;；]+", "", lowered)
    if compact in {
        "网上检索", "在线检索", "检索", "检索文献", "搜索文献", "查找文献",
        "检索所有文献", "搜索所有文献", "检索相关文献", "搜索相关文献",
        "onlinesearch", "searchonline", "search", "searchliterature",
    }:
        return LITERATURE_TOPIC_PRESETS["peptide_tumor"]
    if value in LITERATURE_TOPIC_PRESETS:
        return LITERATURE_TOPIC_PRESETS[value]
    groups = []
    if any(token in lowered for token in (
        "肽", "peptide", "表位", "epitope", "抗原肽", "antigen peptide",
    )):
        groups.append('(peptide OR "antigen peptide" OR epitope)')
    if any(token in lowered for token in ("tcr", "t-cell receptor", "t cell receptor", "受体", "cdr3", "克隆型")):
        groups.append('(TCR OR "T-cell receptor" OR CDR3 OR clonotype)')
    if any(token in lowered for token in ("pmhc", "p-mhc", "peptide-mhc", "肽-mhc", "hla", "mhc", "四聚体", "tetramer", "multimer")):
        groups.append('(pMHC OR "peptide-MHC" OR HLA OR MHC OR tetramer OR multimer)')
    if any(token in lowered for token in ("肿瘤", "癌", "tumor", "tumour", "cancer", "neoantigen", "新抗原")):
        groups.append('(tumor OR tumour OR cancer OR neoantigen OR "tumor antigen" OR "cancer antigen")')
    if any(token in lowered for token in ("结合", "binding", "affinity", "亲和力")):
        groups.append('(binding OR affinity OR staining)')
    if any(token in lowered for token in ("功能", "functional", "cytotoxic", "细胞因子", "cytokine")):
        groups.append('(functional OR cytotoxicity OR cytokine OR activation)')
    disease_map = {
        "黑色素瘤": "melanoma", "乳腺癌": "breast cancer", "肺癌": "lung cancer",
        "结直肠癌": "colorectal cancer", "肝癌": "liver cancer", "卵巢癌": "ovarian cancer",
        "胰腺癌": "pancreatic cancer", "白血病": "leukemia", "淋巴瘤": "lymphoma",
    }
    for chinese, english in disease_map.items():
        if chinese in value:
            groups.append(f'"{english}"')
            break
    if groups:
        return " AND ".join(dict.fromkeys(groups))
    return value

def simplify_local_query(instruction: str) -> str:
    """Remove beginner command words before searching local records."""
    raw = str(instruction or "").strip()
    value = raw
    for marker in (
        "请帮我", "帮我", "请", "查询", "查看", "浏览", "搜索", "检索", "筛选", "列出", "显示",
        "打开", "看看", "找一下", "本地数据库", "本地数据", "本地", "已有数据", "现有数据",
        "全部数据", "所有数据", "相关数据", "数据库", "数据", "记录", "里面的", "中的",
        "全部记录", "所有记录", "已有记录", "现有记录", "我的记录", "当前记录",
        "包含", "关于", "相关的", "中的", "的",
        "正式数据", "正式记录", "全部", "所有", "已有", "现有", "相关", "我的", "当前",
        "query", "search", "lookup", "browse", "show", "list", "local database", "local data", "local", "records", "record",
    ):
        value = re.sub(re.escape(marker), " ", value, flags=re.IGNORECASE)
    # Keep identifier punctuation such as HLA-A*02:01, DOI slashes and
    # pair_key separators intact; only remove sentence punctuation.
    value = re.sub(r"[，。！？、；;()（）]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    compact = re.sub(r"[\s_\-]+", "", value.lower())
    generic = {
        "", "tcr", "pmhc", "tcrpmhc", "tcellreceptor", "all", "全部", "所有",
        "所有记录", "全部记录", "已有记录", "现有记录", "相关记录", "所有数据", "全部数据",
    }
    return "" if value.lower() in generic or compact in {re.sub(r"[\s_\-]+", "", item.lower()) for item in generic} else value

def _canonical_source_type(value: Any, fallback: str = "database") -> str:
    """Convert common source labels to the controlled database/literature values."""
    token = str(value or "").strip().lower()
    if token in SOURCE_TYPES:
        return token
    if any(marker in token for marker in ("literature", "paper", "publication", "journal", "pmid", "doi", "文献", "论文")):
        return "literature"
    if any(marker in token for marker in ("database", "db", "export", "curated", "repository", "数据库")):
        return "database"
    return fallback if fallback in SOURCE_TYPES else "database"

def _normalise_evidence_tags(value: Any, fallback: list[str] | None = None) -> list[str]:
    """Map explicit evidence labels to controlled tags without treating unknown text as proof."""
    default = [tag for tag in (fallback or []) if tag in EVIDENCE_TAGS]
    if isinstance(value, list):
        raw = " ".join(str(item or "") for item in value)
    else:
        raw = str(value or "").strip()
    if not raw:
        return list(dict.fromkeys(default))
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            raw = " ".join(str(item or "") for item in parsed)
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    lowered = raw.lower()
    negative_experiment = bool(re.search(r"(?:no|not|without|未|无|没有).{0,10}(?:experiment|validation|实验|验证)", lowered))
    tag_markers = {
        "explicit_experimental_validation": ("explicit_experimental_validation", "明确说明有实验验证", "experimental validation", "experimentally validated", "实验验证"),
        "binding_assay": ("binding_assay", "结合实验", "binding assay", "affinity assay", "结合测定"),
        "tetramer_staining": ("tetramer_staining", "四聚体/多聚体染色", "tetramer", "multimer", "四聚体", "多聚体"),
        "functional_assay": ("functional_assay", "功能实验", "functional assay", "function assay", "功能测定"),
        "structural_validation": ("structural_validation", "结构验证", "structural validation", "structure", "pdb", "结构"),
        "independent_replication": ("independent_replication", "独立重复验证", "independent replication", "replication", "independent validation", "独立重复"),
        "paper_table_or_supplement": ("paper_table_or_supplement", "正文表格或补充材料定位", "supplement", "table", "补充材料", "表格"),
        "database_curated": ("database_curated", "数据库整理来源", "database curated", "curated", "数据库整理"),
        "evidence_unclear": ("evidence_unclear", "证据不明确", "unclear", "unknown", "not reported", "不明确", "未知"),
    }
    resolved = []
    for tag, markers in tag_markers.items():
        if tag == "explicit_experimental_validation" and negative_experiment:
            continue
        if any(marker.lower() in lowered for marker in markers):
            resolved.append(tag)
    return list(dict.fromkeys(resolved or default))

def validate_import_row(normalized: dict[str, Any], pair_key: str = "") -> list[str]:
    """Return deterministic completeness warnings without inferring biological facts."""
    flags: list[str] = []
    alpha = str(normalized.get("tcr_alpha_cdr3") or "").strip()
    beta = str(normalized.get("tcr_beta_cdr3") or "").strip()
    if not alpha and not beta:
        flags.append("missing_tcr")
    else:
        if not alpha:
            flags.append("missing_tcr_alpha")
        if not beta:
            flags.append("missing_tcr_beta")
    if not str(normalized.get("peptide") or "").strip():
        flags.append("missing_peptide")
    if not str(normalized.get("mhc_allele") or "").strip():
        flags.append("missing_mhc")
    if not str(normalized.get("binding_outcome_as_reported") or "").strip():
        flags.append("missing_outcome")
    if not str(normalized.get("source_reference") or "").strip():
        flags.append("missing_reference")
    if not pair_key:
        flags.append("no_pair_key")
    return flags

def _iter_source_rows(path: Path):
    """Yield headers and row dictionaries for CSV, TSV, or XLSX streams."""
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        delimiter = "\t" if suffix == ".tsv" else ","
        handle = path.open("r", encoding="utf-8-sig", newline="")
        reader = csv.DictReader(handle, delimiter=delimiter)
        headers = reader.fieldnames or []

        def rows():
            try:
                for raw in reader:
                    yield {key: str(value or "") for key, value in raw.items()}
            finally:
                handle.close()

        return headers, rows()
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
        worksheet = workbook.active
        values = worksheet.iter_rows(values_only=True)
        raw_headers = next(values, ())
        headers = [str(value or "").strip() for value in raw_headers]

        def rows():
            try:
                for values_row in values:
                    yield {
                        headers[index]: str(value or "")
                        for index, value in enumerate(values_row)
                        if index < len(headers) and headers[index]
                    }
            finally:
                workbook.close()

        return headers, rows()
    raise ValueError("首版导入支持 CSV、TSV 和 XLSX。")

def normalize_import_row(raw: dict[str, Any], mapping: dict[str, str] | None = None) -> dict[str, str]:
    """Map common source column names to stable TCR-pMHC fields."""
    by_token = {_header_token(key): str(value or "").strip() for key, value in raw.items()}
    result = {field: "" for field in IMPORT_ALIASES}
    for field, aliases in IMPORT_ALIASES.items():
        mapped_header = str((mapping or {}).get(field, "")).strip()
        if mapped_header and mapped_header in raw:
            result[field] = str(raw.get(mapped_header) or "").strip()
            continue
        for alias in aliases:
            value = by_token.get(_header_token(alias), "")
            if value:
                result[field] = value
                break
    for field in ("tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele"):
        result[field] = _normalise_sequence(result[field])
    result["source_record_id"] = result["source_record_id"].strip()
    result["binding_outcome_as_reported"] = result["binding_outcome_as_reported"].strip()
    result["source_reference"] = result["source_reference"].strip()
    result["journal"] = result["journal"].strip()
    result["source_type"] = result["source_type"].strip()
    result["source_database"] = result["source_database"].strip()
    result["evidence_tags"] = result["evidence_tags"].strip()
    result["antigen_description"] = result["antigen_description"].strip()
    result["antigen_class"] = _normalise_antigen_class(result["antigen_class"], result["antigen_description"])
    result["antigen_evidence_tags"] = _normalise_antigen_evidence_tags(
        result["antigen_evidence_tags"], result["antigen_description"],
    )
    return result

def list_runtime_events(run_id: str, limit: int = 1000) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM agent_runtime_events WHERE run_id=? ORDER BY sequence_no LIMIT ?",
        (str(run_id or ""), max(1, min(int(limit or 1000), 10000))),
    ).fetchall()
    conn.close()
    result = []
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
        result.append(item)
    return result

def update_agent_conversation(conversation_id: str, *, title: str | None = None,
                              status: str | None = None,
                              session_context: dict[str, Any] | None = None,
                              active_run_id: str | None = None) -> bool:
    key = str(conversation_id or "").strip()
    if not key:
        return False
    fields = []
    values: list[Any] = []
    if title is not None:
        fields.append("title=?")
        values.append(str(title).strip()[:160] or "新对话")
    if status is not None:
        fields.append("status=?")
        values.append(str(status))
    if session_context is not None:
        fields.append("session_context_json=?")
        values.append(json.dumps(session_context, ensure_ascii=False))
    if active_run_id is not None:
        fields.append("active_run_id=?")
        values.append(str(active_run_id or ""))
    if not fields:
        return False
    fields.append("updated_at=?")
    values.extend([utc_now(), key])
    conn = connect()
    cursor = conn.execute(f"UPDATE agent_conversations SET {', '.join(fields)} WHERE conversation_id=?", tuple(values))
    conn.commit()
    conn.close()
    return cursor.rowcount > 0

def save_label_definition(label_key: str, label_name: str, group_key: str,
                          description: str = "", scope: str = "peptide",
                          aliases: list[str] | None = None,
                          criteria: dict[str, Any] | None = None,
                          label_id: str = "", actor: str = "gui_user") -> dict[str, Any]:
    """Create or version an editable label definition."""
    key = re.sub(r"[^a-zA-Z0-9_]+", "_", str(label_key or "").strip()).strip("_").lower()
    key = canonical_label_key(key)
    if key in PEPTIDE_CLASSIFICATION_CLASSES and key != "unclassified":
        label_name = PEPTIDE_CLASSIFICATION_CLASSES[key]
    name = str(label_name or "").strip()
    group = str(group_key or "custom").strip() or "custom"
    scope_key = str(scope or "peptide").strip().lower()
    if not key or not name:
        raise ValueError("标签键和值不能为空")
    if scope_key not in {"peptide", "paper", "both"}:
        raise ValueError("标签适用对象必须是 peptide、paper 或 both")
    aliases_value = [str(item).strip() for item in (aliases or []) if str(item).strip()]
    criteria_value = criteria if isinstance(criteria, dict) else {}
    conn = connect()
    existing = conn.execute("SELECT * FROM label_definitions WHERE label_id=? OR label_key=?", (label_id or "", key)).fetchone()
    now = utc_now()
    if existing:
        next_version = int(existing["version"] or 1) + 1
        resolved_id = str(existing["label_id"])
        conn.execute(
            "UPDATE label_definitions SET label_key=?,label_name=?,group_key=?,description=?,scope=?,version=?,aliases_json=?,criteria_json=?,updated_at=? WHERE label_id=?",
            (key, name, group, str(description or ""), scope_key, next_version,
             json.dumps(aliases_value, ensure_ascii=False), json.dumps(criteria_value, ensure_ascii=False), now, resolved_id),
        )
        conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("audit", f"label_definition|{resolved_id}|{time.time_ns()}"), "label_definition", resolved_id,
             "definition", "", json.dumps({"name": name, "group": group, "version": next_version}, ensure_ascii=False),
             "修改肿瘤抗原肽标签定义", "[]", "", actor or "gui_user", now),
        )
    else:
        resolved_id = stable_id("label", key)
        conn.execute(
            "INSERT INTO label_definitions(label_id,label_key,label_name,group_key,description,scope,active,version,aliases_json,criteria_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (resolved_id, key, name, group, str(description or ""), scope_key, 1, 1,
             json.dumps(aliases_value, ensure_ascii=False), json.dumps(criteria_value, ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("audit", f"label_definition_create|{resolved_id}|{time.time_ns()}"), "label_definition", resolved_id,
             "definition", "", name, "新增肿瘤抗原肽标签", "[]", "", actor or "gui_user", now),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM label_definitions WHERE label_id=?", (resolved_id,)).fetchone()
    conn.close()
    return dict(row) if row else {}

def review_label_assignment(assignment_id: str, status: str, actor: str = "gui_user", note: str = "") -> None:
    status = str(status or "suggested")
    if status not in LABEL_REVIEW_STATUSES:
        raise ValueError(f"不支持的标签审核状态：{status}")
    conn = connect()
    row = conn.execute("SELECT * FROM label_assignments WHERE assignment_id=?", (str(assignment_id),)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown label assignment: {assignment_id}")
    if status in {"confirmed", "confirmed_metadata"}:
        locator_status = str(row["locator_status"] or "missing").lower()
        try:
            evidence_ids = json.loads(row["evidence_ids_json"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            evidence_ids = []
        has_evidence = isinstance(evidence_ids, list) and bool(evidence_ids)
        if has_evidence:
            evidence_values = [str(value).strip() for value in evidence_ids if str(value).strip()]
            placeholders = ",".join("?" for _ in evidence_values)
            found = {
                str(item[0]) for item in conn.execute(
                    f"SELECT evidence_id FROM evidence_items WHERE evidence_id IN ({placeholders})",
                    tuple(evidence_values),
                ).fetchall()
            } if evidence_values else set()
            if len(found) != len(set(evidence_values)):
                conn.close()
                raise ValueError("标签引用了不存在的 evidence_id，不能确认")
        if status == "confirmed" and locator_status == "metadata":
            status = "confirmed_metadata"
        if status == "confirmed_metadata" and locator_status != "metadata":
            status = "confirmed"
        if status == "confirmed" and (locator_status not in {"fulltext", "supplement", "abstract"} or not has_evidence):
            conn.close()
            raise ValueError("标签需要正文、补充材料或摘要定位，并至少关联一个 evidence_id 后才能确认")
        if status == "confirmed_metadata" and locator_status != "metadata":
            conn.close()
            raise ValueError("仅元数据标签必须使用 metadata 定位")
    previous = str(row["review_status"] or "suggested")
    conn.execute(
        "UPDATE label_assignments SET review_status=?,reviewer=?,reviewed_at=?,rationale=CASE WHEN ?<>'' THEN ? ELSE rationale END,updated_at=? WHERE assignment_id=?",
        (status, actor or "gui_user", utc_now(), str(note or ""), str(note or ""), utc_now(), str(assignment_id)),
    )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"label_assignment|{assignment_id}|{time.time_ns()}"), "label_assignment", str(assignment_id),
         "review_status", previous, status, note or "人工审核肿瘤抗原肽标签", row["evidence_ids_json"] or "[]", row["run_id"] or "", actor or "gui_user", utc_now()),
    )
    conn.commit()
    conn.close()

def _peptide_origin_training_examples(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build Agent-context examples with audited labels, weak labels and unlabeled rows."""
    from peptide_classifier import CLASS_KEYS, build_feature_text, training_readiness

    def _normalise_evidence_quote(value: Any) -> str:
        """Normalize PDF line-wrap and punctuation spacing for quote checks.

        Evidence support still requires a stored evidence ID and locator.  This
        normalization only accounts for extraction artifacts such as ``RNA
        ( MCPH1-AS1)`` versus ``RNA (MCPH1-AS1)`` and ligature characters.
        """
        import unicodedata

        text = unicodedata.normalize("NFKC", str(value or ""))
        text = text.replace("\u00ad", "")
        text = re.sub(r"\s+", " ", text).strip().casefold()
        # PDF text often inserts spaces before/after punctuation at line wraps.
        text = re.sub(r"\s+([\(\)\[\]\{\},;:/])", r"\1", text)
        text = re.sub(r"([\(\[\{])\s+", r"\1", text)
        text = re.sub(r"\s+([\)\]\}])", r"\1", text)
        text = re.sub(r"\s*-\s*", "-", text)
        return text

    rows = conn.execute(
        """SELECT c.*, s.pmid AS study_pmid, s.doi AS study_doi,
                  s.title AS study_title, s.journal AS study_journal,
                  r.provider AS run_provider, r.model AS run_model, r.status AS run_status,
                  EXISTS (
                      SELECT 1 FROM audit_log a
                      WHERE a.entity_type='candidate_observation'
                        AND a.entity_id=c.candidate_id
                        AND a.field_name='confirmed_class'
                        AND TRIM(COALESCE(a.new_value,''))=TRIM(COALESCE(c.confirmed_class,''))
                  ) AS has_class_confirmation_audit
            FROM candidate_observations c
            LEFT JOIN studies s ON s.study_id=c.study_id
            LEFT JOIN agent_runs r ON r.run_id=c.run_id
            WHERE c.data_profile='peptide_observation'
              AND c.review_status<>'rejected'
            ORDER BY c.reviewed_at DESC, c.created_at DESC""",
    ).fetchall()
    diagnostics = {
        "audited_candidates": 0,
        "agent_weak_label_candidates": 0,
        "unlabeled_candidates": 0,
        "eligible_examples": 0,
        "excluded_incomplete": 0,
        "eligible_incomplete_source_review": 0,
        "excluded_incomplete_run": 0,
        "excluded_debug_run": 0,
        "excluded_missing_paper": 0,
        "excluded_missing_sequence": 0,
        "excluded_missing_class_evidence": 0,
        "excluded_missing_agent_context": 0,
        "recovered_legacy_evidence_context": 0,
        "excluded_conflicting_labels": 0,
        "excluded_duplicate_records": 0,
        "evidence_derived_labels": 0,
    }
    # A single paper can enter through PubMed, a DOI-backed archive record,
    # and a local file import.  Resolve those aliases before grouping so the
    # classifier's paper count and grouped cross-validation do not treat one
    # source as several independent papers.
    def _normalise_doi(value: Any) -> str:
        text = str(value or "").strip().casefold()
        text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text)
        return text.strip().rstrip(".,;)")

    canonical_by_pmid: dict[str, str] = {}
    canonical_by_doi: dict[str, str] = {}
    canonical_by_study: dict[str, str] = {}
    study_rows = conn.execute(
        "SELECT study_id,pmid,doi FROM studies WHERE study_id IS NOT NULL"
    ).fetchall()
    for study_row in study_rows:
        study_key = str(study_row["study_id"] or "").strip()
        pmid_key = str(study_row["pmid"] or "").strip()
        doi_key = _normalise_doi(study_row["doi"])
        canonical = f"PMID:{pmid_key}" if pmid_key else (
            f"DOI:{doi_key}" if doi_key else study_key
        )
        if study_key:
            canonical_by_study[study_key] = canonical
        if pmid_key:
            canonical_by_pmid[pmid_key] = f"PMID:{pmid_key}"
        if doi_key and pmid_key:
            # Prefer the stable PubMed identity whenever both identifiers are
            # available; archive-only rows will resolve to it on the next pass.
            canonical_by_doi[doi_key] = f"PMID:{pmid_key}"
        elif doi_key and doi_key not in canonical_by_doi:
            canonical_by_doi[doi_key] = canonical

    # Local imports may predate the studies metadata row.  The stable filename
    # still identifies the known Chong et al. 2020 paper and can be joined to
    # its DOI/PMID-backed records without counting it a second time.
    local_source_aliases = {
        "local:chong_2020_noncanonical_peptides_natcommun.pdf":
            "10.1038/s41467-020-14968-9",
    }
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    run_output_cache: dict[str, dict[str, Any]] = {}
    for row in rows:
        run_status = str(row["run_status"] or "").strip().lower()
        run_identity = " ".join((
            str(row["run_provider"] or ""), str(row["run_model"] or ""),
        )).strip().lower()
        if any(marker in run_identity for marker in ("test", "mock", "fixture", "fake", "debug")):
            diagnostics["excluded_debug_run"] += 1
            continue
        extraction_complete = _normalise_extraction_status(
            row["extraction_status"], "incomplete"
        ) == "completed"
        if not extraction_complete:
            # A source-label review can finish after an earlier extraction
            # request stopped. Keep the UI state as ``incomplete`` (the
            # article extraction is still incomplete), but allow the row to
            # train the origin classifier when the completed review supplies
            # a direct label, sequence, locator, and quote.
            try:
                pre_payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                pre_payload = {}
            if not isinstance(pre_payload, dict):
                pre_payload = {}
            source_run_id = str(pre_payload.get("source_class_agent_run_id") or "").strip()
            source_status = ""
            if source_run_id:
                source_row = conn.execute(
                    "SELECT status FROM agent_runs WHERE run_id=?", (source_run_id,)
                ).fetchone()
                source_status = str(source_row["status"] or "").strip().lower() if source_row else ""
            has_source_label = str(
                row["provisional_class"] or pre_payload.get("provisional_class") or ""
            ).strip() in CLASS_KEYS
            pre_class_evidence_ids = _decode_json_string_list(
                row["classification_evidence_ids"]
            )
            if not pre_class_evidence_ids:
                pre_class_evidence_ids = _decode_json_string_list(
                    pre_payload.get("classification_evidence_ids")
                )
            has_source_evidence = bool(
                pre_class_evidence_ids
                and str(
                    row["classification_quote"]
                    or pre_payload.get("classification_quote")
                    or ""
                ).strip()
            )
            if source_status != "completed" or not has_source_label or not has_source_evidence:
                diagnostics["excluded_incomplete"] += 1
                continue
            diagnostics["eligible_incomplete_source_review"] += 1
        study_id = str(row["study_id"] or "").strip()
        if not study_id:
            diagnostics["excluded_missing_paper"] += 1
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        # A source-label review is a completed Agent run layered over an
        # earlier extraction checkpoint.  Older extraction runs can remain
        # marked paused after saving all three completed stages; when the
        # observation itself is complete and the review run is completed, it
        # is still a valid weak-label training example.
        if run_status != "completed":
            source_run_id = str(payload.get("source_class_agent_run_id") or "").strip()
            source_status = ""
            if source_run_id:
                source_row = conn.execute(
                    "SELECT status,provider,model FROM agent_runs WHERE run_id=?",
                    (source_run_id,),
                ).fetchone()
                source_status = str(source_row["status"] or "").strip().lower() if source_row else ""
            if source_status != "completed":
                diagnostics["excluded_incomplete_run"] += 1
                continue
        paper_pmid = str(row["study_pmid"] or payload.get("source_pmid") or "").strip()
        paper_doi = str(row["study_doi"] or payload.get("source_doi") or payload.get("doi") or "").strip()
        paper_group = (
            canonical_by_pmid.get(paper_pmid)
            or canonical_by_doi.get(_normalise_doi(paper_doi))
            or canonical_by_study.get(study_id)
        )
        if not paper_group:
            alias_doi = local_source_aliases.get(study_id.casefold())
            paper_group = canonical_by_doi.get(alias_doi or "") if alias_doi else ""
        paper_group = paper_group or (
            f"PMID:{paper_pmid}" if paper_pmid else
            f"DOI:{_normalise_doi(paper_doi)}" if paper_doi else study_id
        )
        sequence = re.sub(r"\s+", "", str(payload.get("peptide") or payload.get("peptide_sequence") or "")).upper()
        if not sequence or sequence.lower() in {"null", "none", "unknown", "未提取", "未报告"}:
            diagnostics["excluded_missing_sequence"] += 1
            continue
        class_evidence_ids = _decode_json_string_list(row["classification_evidence_ids"])
        if not class_evidence_ids:
            class_evidence_ids = _decode_json_string_list(
                payload.get("classification_evidence_ids")
            )
        evidence_rows = _peptide_origin_evidence(conn, study_id, class_evidence_ids)
        valid_ids = {item["evidence_id"] for item in evidence_rows}
        class_evidence_ids = [item for item in class_evidence_ids if item in valid_ids]
        evidence_locator = str(row["classification_locator"] or payload.get("classification_locator") or "").strip()
        cited_locators = [item["locator"] for item in evidence_rows if item["evidence_id"] in class_evidence_ids and item["locator"]]
        class_quote = str(row["classification_quote"] or payload.get("classification_quote") or "").strip()
        normalize_quote = _normalise_evidence_quote
        def _quote_supported_by_evidence(quote: str, source_quote: str) -> bool:
            """Accept OCR punctuation differences while keeping quote support local.

            Agent classification quotes are often short excerpts reconstructed
            from a larger evidence item.  Exact substring matching rejects
            valid quotes when XML/PDF extraction changes parentheses or spaces.
            Require the same sequence token plus a direct peptide/origin marker
            in the same stored evidence item before accepting the quote.
            """
            normalized_quote = normalize_quote(quote)
            normalized_source = normalize_quote(source_quote)
            if not normalized_quote or not normalized_source:
                return False
            if normalized_quote in normalized_source:
                return True
            sequence_tokens = []
            for token in re.findall(r"[A-Za-z][A-Za-z_*-]{4,30}", str(quote or "")):
                compact = re.sub(r"[_*-]", "", token)
                uppercase_count = sum(1 for char in token if char.isupper())
                if len(compact) >= 6 and uppercase_count >= 4:
                    sequence_tokens.append(compact.casefold())
            if not sequence_tokens:
                return False
            source_compact = re.sub(r"[^a-z0-9]", "", str(source_quote or "").casefold())
            has_origin_marker = bool(re.search(
                r"peptide|epitope|antigen|ligand|derived|encoded|translated|"
                r"mutation|mutant|frameshift|phospho|glycosyl|citrullin|"
                r"non[- ]?coding|canonical|wild[- ]?type|\bwt\b|肽|抗原|突变|修饰",
                str(source_quote or ""), re.IGNORECASE,
            ))
            return has_origin_marker and any(token in source_compact for token in sequence_tokens)

        quote_supported = bool(class_quote) and any(
            _quote_supported_by_evidence(class_quote, str(item.get("quote") or ""))
            for item in evidence_rows if item.get("quote")
        )
        if bool(row["has_class_confirmation_audit"]):
            label = str(row["confirmed_class"] or "").strip()
            label_source = "human_confirmed"
            diagnostics["audited_candidates"] += 1
        else:
            label = str(row["provisional_class"] or payload.get("provisional_class") or "").strip()
            # Keep an explicit ``unclassified`` value long enough for the
            # evidence-backed correction pass below.  Older extraction runs
            # used this value for WT/canonical controls; dropping it here
            # made the later WT rule unreachable and silently lost valid
            # training examples.  It is still excluded after correction if
            # no decisive evidence maps it to one of the five leaf classes.
            label_source = "agent_weak" if label in CLASS_KEYS else "unlabeled"
            if label_source == "agent_weak":
                diagnostics["agent_weak_label_candidates"] += 1
        if label not in CLASS_KEYS and label != "unclassified":
            label = ""
            label_source = "unlabeled"
        if label:
            if not class_evidence_ids or not (evidence_locator or cited_locators) or not quote_supported:
                diagnostics["excluded_missing_class_evidence"] += 1
                label = ""
                label_source = "unlabeled"
        payload.update({
            "classification_evidence_ids": class_evidence_ids,
            "classification_locator": evidence_locator or "; ".join(cited_locators),
            "classification_quote": class_quote if quote_supported else "",
            "source_article": str(row["study_title"] or payload.get("source_article") or ""),
            "source_pmid": paper_pmid,
            "source_journal": str(row["study_journal"] or payload.get("source_journal") or ""),
        })
        # A source-label pass is a second Agent run.  Preserve the original
        # extraction context and add the source-review context so weak labels
        # remain auditable training examples after the review pass.
        material_parts = []
        material_run_ids = [str(row["run_id"] or "").strip()]
        source_run_id = str(payload.get("source_class_agent_run_id") or "").strip()
        if source_run_id and source_run_id not in material_run_ids:
            material_run_ids.append(source_run_id)
        for material_run_id in material_run_ids:
            if not material_run_id:
                continue
            part = _peptide_origin_agent_material(
                conn, material_run_id, study_id,
                str(payload.get("entity_id") or ""), sequence,
                _decode_json_string_list(row["evidence_ids"]),
                run_output_cache=run_output_cache,
            )
            if part.get("has_intermediate_context"):
                material_parts.append(part)
        if material_parts:
            agent_material = {
                "agent_context": "\n--- source review context ---\n".join(
                    str(part.get("agent_context") or "") for part in material_parts
                ),
                "evidence_text": "\n".join(
                    str(part.get("evidence_text") or "") for part in material_parts
                ),
                "evidence_ids": list(dict.fromkeys(
                    evidence_id for part in material_parts
                    for evidence_id in (part.get("evidence_ids") or [])
                )),
                "locations": list(dict.fromkeys(
                    location for part in material_parts
                    for location in (part.get("locations") or [])
                )),
                "quotes": [
                    quote for part in material_parts
                    for quote in (part.get("quotes") or [])
                ][:24],
                "stage_count": sum(int(part.get("stage_count") or 0) for part in material_parts),
                "has_intermediate_context": True,
            }
        else:
            agent_material = {
                "agent_context": "", "evidence_text": "", "evidence_ids": [],
                "locations": [], "quotes": [], "stage_count": 0,
                "has_intermediate_context": False,
            }
        # Older completed extraction runs stored the candidate-specific quote
        # and evidence IDs but did not persist a stage-shaped Agent result.
        # Recover a bounded, auditable context from those same fields so a
        # valid labeled example is not discarded solely because it predates
        # the current checkpoint schema.  Do not use unrelated paper text or
        # infer a class here; the label and evidence gates above remain intact.
        if not agent_material["has_intermediate_context"] and (class_quote or evidence_rows):
            recovered_evidence = [
                item for item in evidence_rows
                if item.get("evidence_id") in set(class_evidence_ids)
                and item.get("quote")
            ]
            recovered_text = "\n".join(
                f"[{item['evidence_id']} | {item['locator']}] {item['quote']}"
                for item in recovered_evidence
            )[:24000]
            recovered_context_parts = [
                "Recovered legacy Agent context from the candidate's saved evidence.",
                f"Peptide sequence: {sequence}",
                f"Peptide type: {str(payload.get('peptide_type') or '').strip()}",
                f"Source gene/protein: {str(payload.get('source_gene') or '').strip()}",
                f"Mutation or modification: {str(payload.get('mutation_type') or '').strip()}",
                f"Original origin text: {str(payload.get('original_origin_text') or '').strip()}",
                f"Classification rationale: {str(row['classification_rationale'] or payload.get('classification_rationale') or '').strip()}",
            ]
            recovered_context = "\n".join(
                item for item in recovered_context_parts if item.rsplit(": ", 1)[-1].strip()
            )
            if class_quote and class_quote not in recovered_text:
                recovered_text = f"{recovered_text}\nclassification evidence: {class_quote}".strip()
            if recovered_context or recovered_text:
                agent_material = {
                    "agent_context": recovered_context,
                    "evidence_text": recovered_text,
                    "evidence_ids": [item["evidence_id"] for item in recovered_evidence],
                    "locations": list(dict.fromkeys(
                        item["locator"] for item in recovered_evidence if item.get("locator")
                    )),
                    "quotes": [item["quote"] for item in recovered_evidence][:12],
                    "stage_count": 0,
                    "has_intermediate_context": True,
                    "context_recovery": "legacy_evidence",
                }
                diagnostics["recovered_legacy_evidence_context"] += 1
        if not agent_material["has_intermediate_context"]:
            diagnostics["excluded_missing_agent_context"] += 1
            continue
        # Classify against the candidate-specific origin quote only.  The
        # complete Agent/evidence context can contain a paper-level discussion
        # of non-canonical ligands next to a direct canonical or mutation row;
        # feeding that broad context into the correction heuristic can
        # overwrite an evidence-backed label.  The Agent source pass already
        # performs the cross-fragment interpretation, while this call only
        # applies deterministic corrections visible in the saved quote.
        label_context = "\n".join(filter(None, (
            class_quote,
            str(row["original_origin_text"] or payload.get("original_origin_text") or "").strip(),
        )))
        label = evidence_backed_peptide_origin_classification(
            label, label_context, "",
        ) if label else label
        # ``unclassified`` is a review state, never a classifier target.
        # Keep only labels resolved to a controlled leaf class.
        if label not in CLASS_KEYS:
            label = ""
            if label_source != "human_confirmed":
                label_source = "unlabeled"
        if label in CLASS_KEYS and label_source == "unlabeled":
            label_source = "agent_weak"
            diagnostics["evidence_derived_labels"] += 1
        if not label:
            diagnostics["unlabeled_candidates"] += 1
        combined_evidence_text = agent_material["evidence_text"]
        if quote_supported and class_quote and class_quote not in combined_evidence_text:
            combined_evidence_text = f"{combined_evidence_text}\nclassification evidence: {class_quote}".strip()
        grouped[(paper_group, sequence)].append({
            "candidate_id": str(row["candidate_id"]),
            "label": label,
            "label_source": label_source,
            "group": paper_group,
            "sequence_key": sequence,
            "text": build_feature_text(payload, combined_evidence_text, agent_material["agent_context"]),
        })

    examples: list[dict[str, Any]] = []
    for (study_id, sequence), duplicates in grouped.items():
        human_labels = {item["label"] for item in duplicates if item["label_source"] == "human_confirmed"}
        weak_labels = {item["label"] for item in duplicates if item["label_source"] == "agent_weak"}
        if len(human_labels) > 1:
            diagnostics["excluded_conflicting_labels"] += len(duplicates)
            continue
        if human_labels:
            selected_label = next(iter(human_labels))
            selected_source = "human_confirmed"
        elif len(weak_labels) == 1:
            selected_label = next(iter(weak_labels))
            selected_source = "agent_weak"
        elif len(weak_labels) > 1:
            diagnostics["excluded_conflicting_labels"] += len(duplicates)
            continue
        else:
            selected_label = ""
            selected_source = "unlabeled"
        ordered = sorted(duplicates, key=lambda item: item["candidate_id"])
        texts = list(dict.fromkeys(item["text"] for item in ordered if item["text"].strip()))
        if not texts:
            diagnostics["excluded_missing_agent_context"] += len(duplicates)
            continue
        examples.append({
            "label": selected_label,
            "label_source": selected_source,
            "group": study_id,
            "sequence_key": sequence,
            "text": "\n--- duplicate reviewed observations ---\n".join(texts)[:24000],
        })
        diagnostics["excluded_duplicate_records"] += max(0, len(duplicates) - 1)
    diagnostics["eligible_examples"] = len(examples)
    diagnostics["training_label_sources"] = {
        source: sum(1 for item in examples if item.get("label_source") == source)
        for source in ("human_confirmed", "agent_weak", "unlabeled")
    }
    diagnostics["readiness"] = training_readiness(examples)
    return examples, diagnostics

def _refresh_unconfirmed_peptide_classifier_suggestions(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT candidate_id,study_id,payload_json,evidence_ids,confirmed_class,review_status "
        "FROM candidate_observations WHERE data_profile='peptide_observation' AND extraction_status='completed' "
        "AND COALESCE(confirmed_class,'')='' AND review_status<>'rejected'"
    ).fetchall()
    updated = 0
    abstained = 0
    skipped = 0
    for row in rows:
        has_confirmation_audit = conn.execute(
            "SELECT 1 FROM audit_log WHERE entity_type='candidate_observation' AND entity_id=? "
            "AND field_name='confirmed_class' LIMIT 1", (row["candidate_id"],),
        ).fetchone()
        if has_confirmation_audit:
            skipped += 1
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            skipped += 1
            continue
        evidence_ids = _decode_json_string_list(row["evidence_ids"])
        prediction = _attach_peptide_origin_classifier(
            conn, str(row["candidate_id"]), payload, str(row["study_id"] or ""), evidence_ids,
        )
        if prediction is None:
            skipped += 1
        elif prediction.get("status") == "suggested":
            updated += 1
        else:
            abstained += 1
    return {"suggested": updated, "abstained": abstained, "skipped": skipped}

def mutation_mapping_exclusion(row: dict[str, Any]) -> str:
    """Classify why a peptide observation may not enter the mapping cohort.

    ``eligible`` is returned only for a per_peptide scope backed by its own
    evidence triad.  group_level / unstated / unscoped / invalid scopes are
    always excluded, even when a triad happens to be present, so a shared
    origin sentence can never be counted as one mapping per peptide.
    """
    scope = _mutation_mapping_scope_of(row)
    if not scope:
        return "scope_missing"
    if scope == "group_level":
        return "scope_group_level"
    if scope == "unstated":
        return "scope_unstated"
    if scope not in MUTATION_MAPPING_ALLOWED_SCOPES:
        return "scope_invalid"
    return "eligible" if _mutation_mapping_triad_of(row)["complete"] else "triad_missing"

def _supersede_study_observations(conn: sqlite3.Connection, study_id: str,
                                  keep_run_id: str = "",
                                  protect_published: bool = True) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT candidate_id,run_id,review_status FROM candidate_observations "
        f"WHERE study_id=? AND {ACTIVE_RECORD_SQL}", (str(study_id or ""),),
    ).fetchall()
    keep = str(keep_run_id or "").strip()
    keep_adjusted = ""
    if protect_published:
        # A human-published row is the authority for its paper.  Never leave
        # it beside a second effective run: switch the canonical run to the
        # published one instead of silently archiving around it.
        published_runs = sorted({
            str(row["run_id"] or "") for row in rows
            if str(row["review_status"] or "").strip().lower() == "published"
            and str(row["run_id"] or "").strip()
        })
        if published_runs and keep not in published_runs:
            keep = published_runs[-1]
            keep_adjusted = keep
    archived: list[str] = []
    protected: list[str] = []
    for row in rows:
        if keep and str(row["run_id"] or "") == keep:
            continue
        if protect_published and str(row["review_status"] or "").strip().lower() == "published":
            protected.append(str(row["candidate_id"]))
            continue
        conn.execute(
            "UPDATE candidate_observations SET record_status=? WHERE candidate_id=?",
            (SUPERSEDED_RECORD_STATUS, str(row["candidate_id"])),
        )
        archived.append(str(row["candidate_id"]))
    remaining = conn.execute(
        f"SELECT COUNT(*) FROM candidate_observations WHERE study_id=? AND {ACTIVE_RECORD_SQL}",
        (str(study_id or ""),),
    ).fetchone()[0]
    return {
        "study_id": str(study_id or ""), "keep_run_id": keep,
        "keep_adjusted_to_published": keep_adjusted,
        "archived_count": len(archived), "archived_candidate_ids": archived,
        "protected_published": protected, "remaining_active": int(remaining),
    }

def publish_candidate_observation(candidate_id: str, actor: str = "gui_user", reason: str = "",
                                  allow_unconfirmed_labels: bool = False) -> str:
    """Publish one human-approved paper observation into the formal table.

    A candidate observation may have no labels, but a suggested label cannot
    silently become formal data.  Callers that intentionally publish an
    unlabeled record must opt in explicitly and leave that decision in the
    audit reason.
    """
    conn = connect()
    row = conn.execute("SELECT * FROM candidate_observations WHERE candidate_id=?", (candidate_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown candidate observation: {candidate_id}")
    if str(row["record_status"] or ACTIVE_RECORD_STATUS).strip().lower() == SUPERSEDED_RECORD_STATUS:
        conn.close()
        raise PermissionError("该观察已被新版抽取替换（superseded），不能发布")
    if str(row["data_profile"] or "") == "peptide_observation" and _normalise_extraction_status(
        row["extraction_status"], "incomplete",
    ) != "completed":
        conn.close()
        raise PermissionError("抽取未完成的肽观察不能发布")
    if row["review_status"] != "approved":
        conn.close()
        raise PermissionError("论文候选观察必须先人工确认（approved）后才能发布")
    try:
        evidence_ids = json.loads(row["evidence_ids"] or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        evidence_ids = []
    if not isinstance(evidence_ids, list) or not evidence_ids:
        conn.close()
        raise PermissionError("论文候选观察必须至少关联一个 evidence_id")
    placeholders = ",".join("?" for _ in evidence_ids)
    evidence_rows = conn.execute(
        f"SELECT evidence_id FROM evidence_items WHERE evidence_id IN ({placeholders})",
        tuple(str(item) for item in evidence_ids),
    ).fetchall()
    found_evidence = {str(item[0]) for item in evidence_rows}
    if any(str(item) not in found_evidence for item in evidence_ids):
        conn.close()
        raise PermissionError("论文候选观察引用了不存在的 evidence_id")
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    classification_keys_present = any(
        key in payload for key in ("provisional_class", "confirmed_class", "classification_status", "classification_version")
    )
    if str(row["data_profile"] or "") == "peptide_observation" and classification_keys_present:
        classification = _classification_fields(payload)
        publishable_class_status = (
            classification.get("classification_status") == "approved"
            or (classification.get("classification_status") == "unresolved"
                and classification.get("confirmed_class") == "unclassified")
        )
        if not publishable_class_status or not classification.get("confirmed_class"):
            conn.close()
            raise PermissionError("肽观察的主分类必须先由人工确认；来源未确定时可确认 unclassified")
        payload.update(classification)
    if not allow_unconfirmed_labels:
        subjects = [("literature_candidate", str(candidate_id))]
        entity_id = str(payload.get("entity_id") or "").strip()
        if entity_id:
            subjects.append(("peptide_observation", entity_id))
        pending_labels: list[str] = []
        for subject_type, subject_id in subjects:
            pending_labels.extend(
                str(item[0]) for item in conn.execute(
                    "SELECT d.label_name FROM label_assignments a "
                    "JOIN label_definitions d ON d.label_id=a.label_id "
                    "WHERE a.subject_type=? AND a.subject_id=? AND a.review_status='suggested'",
                    (subject_type, subject_id),
                ).fetchall()
            )
        pending_labels.extend(
            str(item[0]) for item in conn.execute(
                "SELECT label_value FROM literature_labels WHERE candidate_id=? AND review_status='suggested'",
                (str(candidate_id),),
            ).fetchall()
        )
        if pending_labels:
            conn.close()
            names = "、".join(dict.fromkeys(pending_labels))
            raise PermissionError(
                f"该观察还有未审核标签（{names}）。请先确认或拒绝标签；若明确跳过标签，请使用允许无标签发布模式。"
            )
    payload.update({
        "candidate_id": candidate_id,
        "run_id": row["run_id"],
        "study_id": row["study_id"] or "",
        "data_profile": row["data_profile"] or "tcr_pmhc",
        "source_type": row["source_type"] or "literature",
        "source_database": row["source_database"] or "literature",
        "journal": row["journal"] or "",
        "source_reference": row["source_reference"] or "",
        "evidence_ids": [str(item) for item in evidence_ids],
        "review_status": "published",
    })
    observation_id = stable_id("observation", f"candidate|{candidate_id}")
    previous = conn.execute("SELECT version,payload_json FROM observations WHERE observation_id=?", (observation_id,)).fetchone()
    version = int(previous["version"]) + 1 if previous else 1
    conn.execute(
        "INSERT OR REPLACE INTO observations(observation_id,source_database,source_table_or_view,source_record_id,pair_key,"
        "provisional_class,confirmed_class,classification_status,classification_basis,classification_confidence,"
        "classification_evidence_ids,classification_locator,classification_quote,classification_rationale,original_origin_text,"
        "classification_version,mutation_evidence_scope,mutation_evidence_ids,mutation_locator,mutation_quote,"
        "mutation_rationale,payload_json,version,published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (observation_id, payload["source_database"], "candidate_observations", candidate_id,
         row["pair_key"] or payload.get("pair_key", ""), payload.get("provisional_class"), payload.get("confirmed_class"),
         payload.get("classification_status"), payload.get("classification_basis"), payload.get("classification_confidence"),
         json.dumps(payload.get("classification_evidence_ids") or [], ensure_ascii=False), payload.get("classification_locator"),
         payload.get("classification_quote"), payload.get("classification_rationale"), payload.get("original_origin_text"),
         payload.get("classification_version"), payload.get("mutation_evidence_scope"),
         json.dumps(payload.get("mutation_evidence_ids") or [], ensure_ascii=False),
         payload.get("mutation_locator"), payload.get("mutation_quote"), payload.get("mutation_rationale"),
         json.dumps(payload, ensure_ascii=False), version, utc_now()),
    )
    conn.execute(
        "UPDATE candidate_observations SET review_status='published',reviewed_at=? WHERE candidate_id=?",
        (utc_now(), candidate_id),
    )
    # Link the stable peptide observation to its formal record while keeping
    # the original candidate/run link intact.
    observation_key = str(payload.get("observation_key") or "").strip()
    if observation_key:
        conn.execute(
            "UPDATE peptide_observation_entities SET formal_observation_id=?,updated_at=? WHERE observation_key=?",
            (observation_id, utc_now(), observation_key),
        )
        conn.execute(
            "UPDATE peptide_observation_links SET formal_observation_id=? WHERE observation_key=? AND candidate_id=?",
            (observation_id, observation_key, candidate_id),
        )
    try:
        payload_entity_id = str(payload.get("entity_id") or "").strip()
    except AttributeError:
        payload_entity_id = ""
    if payload_entity_id:
        linked = conn.execute(
            "SELECT proposal_id,entity_id,field_name,original_value,proposed_value,evidence_ids,status "
            "FROM field_proposals WHERE run_id=? AND entity_id=?",
            (row["run_id"], payload_entity_id),
        ).fetchall()
        for proposal in linked:
            previous_status = str(proposal["status"] or "candidate")
            if previous_status == "published":
                continue
            conn.execute(
                "UPDATE field_proposals SET status='published' WHERE proposal_id=?",
                (proposal["proposal_id"],),
            )
            conn.execute(
                "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (stable_id("audit", f"publish_observation_proposal|{proposal['proposal_id']}|{time.time_ns()}"),
                 "proposal", proposal["entity_id"], proposal["field_name"],
                 proposal["original_value"] or "", proposal["proposed_value"] or "",
                 reason or "随论文观察一并发布", proposal["evidence_ids"] or "[]",
                 row["run_id"] or "", actor, utc_now()),
            )
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id("audit", f"publish_candidate_observation|{candidate_id}|{time.time_ns()}"),
         "observation", observation_id, "candidate_observation_publish",
         previous["payload_json"] if previous else "", json.dumps(payload, ensure_ascii=False),
         reason or "论文候选观察人工发布", row["evidence_ids"], row["run_id"], actor, utc_now()),
    )
    conn.commit()
    conn.close()
    return observation_id

def publish_score(entity_id: str, scores: dict[str, int], actor: str, reason: str,
                  evidence_ids: list[str], run_id: str, mode: str) -> None:
    if mode != "direct_write":
        raise PermissionError("publish_score requires explicit direct_write mode")
    if not evidence_ids:
        raise PermissionError("正式真实性评分必须至少关联一个 evidence_id")
    conn = connect()
    placeholders = ",".join("?" for _ in evidence_ids)
    rows = conn.execute(
        f"SELECT evidence_id FROM evidence_items WHERE evidence_id IN ({placeholders})",
        tuple(str(item) for item in evidence_ids),
    ).fetchall()
    found = {str(row[0]) for row in rows}
    if any(str(item) not in found for item in evidence_ids):
        conn.close()
        raise PermissionError("正式评分引用了不存在的证据")
    previous = conn.execute("SELECT * FROM score_components WHERE entity_id=?", (entity_id,)).fetchone()
    if not previous:
        conn.close()
        raise KeyError(f"No score candidate for {entity_id}")
    if str(previous["review_status"] or "") != "approved":
        conn.close()
        raise PermissionError("真实性评分必须先经过人工确认（approved）后才能发布")
    save_score_proposal(entity_id, run_id, scores, reason, mode, actor, "published", evidence_ids)
    for field in SCORE_FIELDS:
        old = previous[field] if previous else None
        conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("audit", f"{entity_id}|{field}|{time.time_ns()}"), "score", entity_id,
             field, str(old) if old is not None else "", str(scores[field]), reason,
             json.dumps(evidence_ids), run_id, actor, utc_now()),
        )
    conn.commit()
    conn.close()

def publish_proposals(run_id: str, proposals: list[dict[str, Any]], actor: str, reason: str) -> list[str]:
    """Publish model proposals to versioned SQLite records in direct-write mode."""
    conn = connect()
    published = []
    for proposal in proposals:
        entity_id = str(proposal.get("entity_id", ""))
        field_name = str(proposal.get("field_name", ""))
        if not entity_id or not field_name:
            continue
        if field_name not in PUBLISHABLE_FIELDS:
            conn.close()
            raise ValueError(f"不允许发布字段：{field_name}")
        if field_name in {
            "provisional_class", "confirmed_class", "classification_status",
            "classification_basis", "classification_confidence",
            "classification_evidence_ids", "classification_locator",
            "classification_quote", "classification_rationale",
            "original_origin_text", "classification_version", "classification_parent",
        }:
            conn.close()
            raise PermissionError(
                "肽来源分类字段不能通过通用提案发布；请先完成人工分类审核，"
                "再发布对应的候选肽观察。"
            )
        evidence_ids = proposal.get("evidence_ids", [])
        if not isinstance(evidence_ids, list) or not evidence_ids:
            conn.close()
            raise PermissionError(f"字段 {field_name} 缺少证据")
        placeholders = ",".join("?" for _ in evidence_ids)
        evidence_rows = conn.execute(
            f"SELECT evidence_id FROM evidence_items WHERE evidence_id IN ({placeholders})",
            tuple(str(item) for item in evidence_ids),
        ).fetchall()
        found_evidence = {str(row[0]) for row in evidence_rows}
        if any(str(item) not in found_evidence for item in evidence_ids):
            conn.close()
            raise PermissionError(f"字段 {field_name} 引用了不存在的证据")
        # A reviewed field proposal already has a durable ID generated by
        # ``save_proposal``.  Preserve it when supplied so publishing returns
        # and audits the same proposal the reviewer approved.  Direct-write
        # callers without a persisted proposal keep a deterministic fallback
        # for backwards compatibility.
        proposal_id = str(proposal.get("proposal_id") or "").strip()
        if not proposal_id:
            entity_type = str(proposal.get("entity_type") or "").strip()
            proposal_key = (
                f"{run_id}|{entity_type}|{entity_id}|{field_name}"
                if entity_type else f"{run_id}|{entity_id}|{field_name}"
            )
            proposal_id = stable_id("proposal", proposal_key)
        previous = conn.execute(
            "SELECT payload_json, version FROM observations WHERE observation_id=?", (entity_id,)
        ).fetchone()
        old_payload = json.loads(previous[0]) if previous else {}
        new_payload = dict(old_payload)
        new_payload[field_name] = proposal.get("proposed_value")
        classification = _classification_fields(new_payload)
        new_payload.update(classification)
        version = int(previous[1]) + 1 if previous else 1
        conn.execute(
            "INSERT OR REPLACE INTO observations(observation_id,source_database,source_table_or_view,source_record_id,pair_key,"
            "provisional_class,confirmed_class,classification_status,classification_basis,classification_confidence,"
            "classification_evidence_ids,classification_locator,classification_quote,classification_rationale,original_origin_text,"
            "classification_version,payload_json,version,published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (entity_id, proposal.get("source_database", ""), proposal.get("source_table_or_view", ""),
             proposal.get("source_record_id", entity_id), proposal.get("pair_key", ""),
             new_payload.get("provisional_class"), new_payload.get("confirmed_class"), new_payload.get("classification_status"),
             new_payload.get("classification_basis"), new_payload.get("classification_confidence"),
             json.dumps(new_payload.get("classification_evidence_ids") or [], ensure_ascii=False),
             new_payload.get("classification_locator"), new_payload.get("classification_quote"),
             new_payload.get("classification_rationale"), new_payload.get("original_origin_text"),
             new_payload.get("classification_version"), json.dumps(new_payload, ensure_ascii=False), version, utc_now()),
        )
        conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("audit", f"{run_id}|{proposal_id}"), "observation", entity_id, field_name,
             json.dumps(old_payload.get(field_name), ensure_ascii=False),
             json.dumps(proposal.get("proposed_value"), ensure_ascii=False), reason,
             json.dumps(evidence_ids), run_id, actor, utc_now()),
        )
        published.append(proposal_id)
    conn.commit()
    conn.close()
    return published

def search_master_all_sources_page(query: str = "", source: str = "",
                                   limit: int = 100, offset: int = 0,
                                   journal: str = "",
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
    """Serve the master view's "all source types" choice from one merged stream.

    Database rows live in the master CSV; literature rows live in SQLite. The
    source-type selector must be a presentation detail, not force users to know
    which physical store a row came from. When no specific source type is
    requested, merge both stores so "all" really means all. Literature rows
    (small, time-sorted) are placed before database rows; pagination and the
    reported total are computed over the combined sequence.
    """
    literature_common = dict(
        query=query, source=source, journal=journal,
        review_status=review_status, antigen_class=antigen_class,
        evidence_tags=evidence_tags, antigen_evidence_tags=antigen_evidence_tags,
        tag_match_mode=tag_match_mode, label_keys=label_keys,
        label_match_mode=label_match_mode,
        label_ai_confidence_min=label_ai_confidence_min,
        label_evidence_strength_min=label_evidence_strength_min,
        label_locator_statuses=label_locator_statuses,
        include_metadata_labels=include_metadata_labels,
    )
    literature = search_literature_observation_page(
        limit=100000, offset=0, **literature_common,
    )
    lit_rows = literature.get("rows") or []
    lit_total = int(literature.get("total_count") or len(lit_rows))

    database_common = dict(
        source_type="database", journal=journal, antigen_class=antigen_class,
        evidence_tags=evidence_tags, antigen_evidence_tags=antigen_evidence_tags,
        tag_match_mode=tag_match_mode,
    )
    db_total = count_local_records("master", query, source, **database_common)

    total = lit_total + int(db_total)
    start = max(0, int(offset))
    size = max(1, int(limit))
    rows: list[dict[str, Any]] = []
    if start < lit_total:
        rows.extend(lit_rows[start:start + size])
        remaining = size - len(rows)
        if remaining > 0:
            rows.extend(search_records(
                query, source, limit=remaining, offset=0, **database_common,
            ))
    else:
        rows.extend(search_records(
            query, source, limit=size, offset=start - lit_total, **database_common,
        ))
    return {"rows": rows, "total_count": int(total)}

def list_literature_searches(limit: int = 20, include_empty: bool = False) -> list[dict[str, Any]]:
    """List saved literature batches for local recovery and batch selection.

    This function only reads the local SQLite database. It never contacts an
    external index and therefore is safe to call during application startup.
    """
    conn = connect()
    where = "" if include_empty else (
        "WHERE EXISTS (SELECT 1 FROM literature_search_hits h "
        "WHERE h.search_id=s.search_id)"
    )
    rows = conn.execute(
        "SELECT s.search_id,s.query,s.sources_json,s.last_run_at,s.created_at,s.updated_at,"
        "COUNT(DISTINCT h.candidate_id) AS candidate_count,"
        "p.pubmed_offset,p.europepmc_page,p.crossref_cursor,p.openalex_page,"
        "p.pubmed_exhausted,p.europepmc_exhausted,p.crossref_exhausted,p.openalex_exhausted "
        "FROM literature_searches s "
        "LEFT JOIN literature_search_hits h ON h.search_id=s.search_id "
        "LEFT JOIN literature_search_progress p ON p.search_id=s.search_id "
        f"{where} GROUP BY s.search_id "
        "ORDER BY COALESCE(NULLIF(s.last_run_at,''),NULLIF(s.updated_at,''),s.created_at) DESC "
        "LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    conn.close()
    output: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["sources"] = _literature_sources(item.pop("sources_json", "[]"))
        item["candidate_count"] = int(item.get("candidate_count") or 0)
        item["progress"] = {
            key: item.pop(key, default)
            for key, default in _LITERATURE_PROGRESS_DEFAULTS.items()
            if key != "search_id"
        }
        output.append(item)
    return output

def harvest_literature(query: str, sources: list[str] | None = None,
                       max_records: int = 1000, since: str = "", until: str = "",
                       continue_search: bool = False,
                       download_open_access: bool = True,
                       download_abstract: bool = False,
                       search_id: str | None = None,
                       progress_callback=None,
                       pause_callback=None,
                       cancel_callback=None,
                       data_profile: str = "peptide_observation",
                       only_unprocessed: bool = True) -> dict[str, Any]:
    """Discover literature across indexes and resume from per-source cursors."""
    selected = [str(source).lower() for source in (sources or ["pubmed", "europepmc", "crossref", "openalex"])]
    selected = [source for source in selected if source in {"pubmed", "europepmc", "crossref", "openalex"}]
    if not selected:
        raise ValueError("至少选择一个文献来源")
    requested_search_id = str(search_id or "").strip()
    if requested_search_id:
        # A caller that is continuing a cached batch must keep the exact batch
        # identity.  Older callers omit this argument and retain the existing
        # deterministic query/source identity behaviour.
        conn = connect()
        existing = conn.execute(
            "SELECT search_id FROM literature_searches WHERE search_id=?",
            (requested_search_id,),
        ).fetchone()
        conn.close()
        if existing:
            search_id = requested_search_id
        else:
            search_id = save_literature_search(query, selected)
    else:
        search_id = save_literature_search(query, selected)
    progress = _literature_search_progress(str(search_id), reset=not continue_search)
    # Do not infer a date filter from a previous run. A repeated search starts
    # at the requested source position, skips records already in the local
    # candidate cache, and keeps advancing until it finds new papers. Only an
    # explicitly supplied ``since``/``until`` range limits the corpus.
    limit = max(1, min(int(max_records), 100000))
    profile_key = literature_processing_profile(data_profile)
    result_label = "未抽取候选" if only_unprocessed else "候选"
    candidates: list[dict[str, Any]] = []
    source_record_count = 0
    source_errors: list[dict[str, str]] = []
    cancelled = False
    paused = False
    source_labels = {
        "pubmed": "PubMed",
        "europepmc": "Europe PMC",
        "crossref": "Crossref",
        "openalex": "OpenAlex",
    }

    def source_event(source: str, status: str, detail: str) -> None:
        _emit_agent_event(progress_callback, {
            "stage": "source_search",
            "title": f"检索 {source_labels.get(source, source)}",
            "detail": detail,
            "status": status,
            "source": source,
        })

    def poll_controls() -> tuple[bool, bool]:
        """Read cancellation and pause requests without conflating them."""
        cancel_requested = bool(callable(cancel_callback) and cancel_callback())
        pause_requested = bool(callable(pause_callback) and pause_callback())
        return cancel_requested, pause_requested

    cancelled, paused = poll_controls()
    if "pubmed" in selected and not cancelled and not paused:
        source_event("pubmed", "running", "正在查询关键词匹配的 PubMed 记录")
        try:
            offset = max(0, int(progress.get("pubmed_offset", 0)))
            source_count = 0
            while source_count < limit and not int(progress.get("pubmed_exhausted", 0)) and not cancelled:
                batch_size = min(100, limit - source_count)
                batch = search_pubmed_articles(
                    query, batch_size, offset, since, until,
                    pause_callback=pause_callback,
                    cancel_callback=cancel_callback,
                )
                cancelled, paused = poll_controls()
                source_record_count += len(batch)
                eligible_batch = (
                    filter_unprocessed_literature_items(
                        batch, profile_key, exclude_cached=True,
                    )
                    if only_unprocessed else list(batch)
                )
                for item in eligible_batch:
                    item.update({"source": "pubmed", "external_id": item.get("pmid", ""),
                                 "abstract_url": pubmed_abstract_url(item.get("pmid", "")) if item.get("pmid") else ""})
                candidates.extend(eligible_batch)
                source_count += len(eligible_batch)
                offset += batch_size
                progress["pubmed_offset"] = offset
                if not batch and not paused:
                    progress["pubmed_exhausted"] = 1
                    break
                if cancelled or paused:
                    break
            _save_literature_search_progress(search_id, progress)
            source_event("pubmed", "paused" if paused else "completed", f"PubMed 返回 {source_count:,} 篇{result_label}")
        except Exception as exc:
            source_errors.append({"source": "pubmed", "error": str(exc)})
            source_event("pubmed", "failed", f"PubMed 查询失败：{exc}")
    cancelled_now, paused_now = poll_controls()
    cancelled = cancelled or cancelled_now
    paused = paused or paused_now
    if "europepmc" in selected and not cancelled and not paused:
        source_event("europepmc", "running", "正在查询 Europe PMC 记录和开放获取信息")
        try:
            page = max(1, int(progress.get("europepmc_page", 1)))
            source_count = 0
            while source_count < limit and not int(progress.get("europepmc_exhausted", 0)) and not cancelled:
                batch = search_europepmc_articles(query, page, min(100, limit - source_count), since, until)
                cancelled, paused = poll_controls()
                source_record_count += len(batch)
                eligible_batch = (
                    filter_unprocessed_literature_items(
                        batch, profile_key, exclude_cached=True,
                    )
                    if only_unprocessed else list(batch)
                )
                candidates.extend(eligible_batch)
                source_count += len(eligible_batch)
                progress["europepmc_page"] = page + 1
                if not batch and not paused:
                    progress["europepmc_exhausted"] = 1
                    break
                if cancelled or paused:
                    break
                page += 1
            _save_literature_search_progress(search_id, progress)
            source_event("europepmc", "paused" if paused else "completed", f"Europe PMC 返回 {source_count:,} 篇{result_label}")
        except Exception as exc:
            source_errors.append({"source": "europepmc", "error": str(exc)})
            source_event("europepmc", "failed", f"Europe PMC 查询失败：{exc}")
    cancelled_now, paused_now = poll_controls()
    cancelled = cancelled or cancelled_now
    paused = paused or paused_now
    if "crossref" in selected and not cancelled and not paused:
        source_event("crossref", "running", "正在查询 Crossref 论文元数据")
        try:
            cursor = str(progress.get("crossref_cursor") or "*")
            source_count = 0
            while source_count < limit and not int(progress.get("crossref_exhausted", 0)) and not cancelled:
                batch, next_cursor = search_crossref_articles(query, min(100, limit - source_count), cursor, since, until)
                cancelled, paused = poll_controls()
                source_record_count += len(batch)
                eligible_batch = (
                    filter_unprocessed_literature_items(
                        batch, profile_key, exclude_cached=True,
                    )
                    if only_unprocessed else list(batch)
                )
                candidates.extend(eligible_batch)
                source_count += len(eligible_batch)
                progress["crossref_cursor"] = str(next_cursor or cursor)
                if (not batch or next_cursor == cursor) and not paused:
                    progress["crossref_exhausted"] = 1
                    break
                if cancelled or paused:
                    break
                cursor = next_cursor
            _save_literature_search_progress(search_id, progress)
            source_event("crossref", "paused" if paused else "completed", f"Crossref 返回 {source_count:,} 篇{result_label}")
        except Exception as exc:
            source_errors.append({"source": "crossref", "error": str(exc)})
            source_event("crossref", "failed", f"Crossref 查询失败：{exc}")
    cancelled_now, paused_now = poll_controls()
    cancelled = cancelled or cancelled_now
    paused = paused or paused_now
    if "openalex" in selected and not cancelled and not paused:
        source_event("openalex", "running", "正在查询 OpenAlex 论文元数据")
        try:
            page = max(1, int(progress.get("openalex_page", 1)))
            source_count = 0
            while source_count < limit and not int(progress.get("openalex_exhausted", 0)) and not cancelled:
                batch = search_openalex_articles(query, page, min(200, limit - source_count), since, until)
                cancelled, paused = poll_controls()
                source_record_count += len(batch)
                eligible_batch = (
                    filter_unprocessed_literature_items(
                        batch, profile_key, exclude_cached=True,
                    )
                    if only_unprocessed else list(batch)
                )
                candidates.extend(eligible_batch)
                source_count += len(eligible_batch)
                progress["openalex_page"] = page + 1
                if not batch and not paused:
                    progress["openalex_exhausted"] = 1
                    break
                if cancelled or paused:
                    break
                page += 1
            _save_literature_search_progress(search_id, progress)
            source_event("openalex", "paused" if paused else "completed", f"OpenAlex 返回 {source_count:,} 篇{result_label}")
        except Exception as exc:
            source_errors.append({"source": "openalex", "error": str(exc)})
            source_event("openalex", "failed", f"OpenAlex 查询失败：{exc}")

    # Merge the same paper returned by several indexes before it reaches the
    # review queue. PMID and DOI are preferred; normalized titles handle the
    # smaller set of records missing one of those identifiers.
    unique: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}

    def paper_aliases(item: dict[str, Any]) -> list[str]:
        aliases_for_item = []
        pmid = str(item.get("pmid", "")).strip()
        doi = str(item.get("doi", "")).strip().lower().replace("https://doi.org/", "")
        title = re.sub(r"\W+", "", str(item.get("title", "")).lower())
        for prefix, value in (("pmid", pmid), ("doi", doi), ("title", title)):
            if value:
                aliases_for_item.append(f"{prefix}:{value}")
        return aliases_for_item

    for item in candidates:
        item_aliases = paper_aliases(item)
        identity = next((aliases[key] for key in item_aliases if key in aliases), "")
        if not identity:
            identity = item_aliases[0] if item_aliases else ""
        if not identity:
            continue
        existing = unique.get(identity)
        if existing is None:
            unique[identity] = dict(item)
            unique[identity]["fulltext_urls"] = _normalise_fulltext_urls(
                item.get("fulltext_urls") or item.get("fulltext_url")
            )
            unique[identity]["sources"] = [str(item.get("source", ""))]
            unique[identity]["source_records"] = [{
                "source": str(item.get("source", "")),
                "external_id": str(item.get("external_id", "")),
            }]
        else:
            existing.setdefault("sources", []).append(str(item.get("source", "")))
            existing["sources"] = sorted(set(filter(None, existing["sources"])))
            existing.setdefault("source_records", []).append({
                "source": str(item.get("source", "")),
                "external_id": str(item.get("external_id", "")),
            })
            existing["fulltext_url"] = existing.get("fulltext_url") or item.get("fulltext_url", "")
            existing_urls = _normalise_fulltext_urls(existing.get("fulltext_urls"))
            existing_urls.extend(_normalise_fulltext_urls(item.get("fulltext_urls") or item.get("fulltext_url")))
            existing["fulltext_urls"] = list(dict.fromkeys(existing_urls))
            if not existing.get("fulltext_url") and existing["fulltext_urls"]:
                existing["fulltext_url"] = existing["fulltext_urls"][0]
            existing["abstract_url"] = existing.get("abstract_url") or item.get("abstract_url", "")
            existing["open_access"] = bool(existing.get("open_access") or item.get("open_access"))
            existing["pmid"] = existing.get("pmid") or item.get("pmid", "")
            existing["doi"] = existing.get("doi") or item.get("doi", "")
            existing["abstract_text"] = existing.get("abstract_text") or item.get("abstract_text", "")
        for key in item_aliases:
            aliases[key] = identity
    candidates = list(unique.values())

    now = utc_now()
    new_count = 0
    open_count = 0
    conn = connect()
    for item in candidates:
        source = str(item.get("source", ""))
        external_id = str(item.get("external_id", ""))
        if not source or not external_id:
            continue
        canonical_id = stable_id("paper", str(item.get("pmid") or item.get("doi") or re.sub(r"\W+", "", str(item.get("title", "")).lower())))
        candidate_id = stable_id("lit", canonical_id)
        existing = conn.execute(
            "SELECT candidate_id FROM literature_candidates WHERE canonical_id=? OR (source=? AND external_id=?)",
            (canonical_id, source, external_id),
        ).fetchone()
        if existing:
            candidate_id = str(existing[0])
        item["candidate_id"] = candidate_id
        if not existing:
            new_count += 1
        open_count += int(bool(item.get("open_access")))
        conn.execute(
            "INSERT INTO literature_candidates(candidate_id,search_id,source,external_id,pmid,doi,title,journal,year,authors,abstract_url,fulltext_url,open_access,metadata_json,canonical_id,abstract_text,fulltext_status,first_seen_at,last_seen_at,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(candidate_id) DO UPDATE SET search_id=excluded.search_id,source=excluded.source,external_id=excluded.external_id,pmid=excluded.pmid,doi=excluded.doi,title=excluded.title,journal=excluded.journal,year=excluded.year,authors=excluded.authors,abstract_url=excluded.abstract_url,fulltext_url=excluded.fulltext_url,open_access=excluded.open_access,metadata_json=excluded.metadata_json,canonical_id=excluded.canonical_id,abstract_text=excluded.abstract_text,fulltext_status=excluded.fulltext_status,last_seen_at=excluded.last_seen_at,status=CASE WHEN literature_candidates.status IN ('selected','extracting','extracted','error') THEN literature_candidates.status ELSE excluded.status END",
            (candidate_id, search_id, source, external_id, item.get("pmid", ""), item.get("doi", ""), item.get("title", ""), item.get("journal", ""), item.get("year", ""), item.get("authors", ""), item.get("abstract_url", ""), item.get("fulltext_url", ""), int(bool(item.get("open_access"))), json.dumps(item, ensure_ascii=False), canonical_id, item.get("abstract_text", ""), "open" if item.get("open_access") else "metadata_only", now, now, "discovered"),
        )
        source_records = item.get("source_records") if isinstance(item.get("source_records"), list) else []
        if not source_records:
            source_records = [{"source": source, "external_id": external_id}]
        for source_record in source_records:
            hit_source = str(source_record.get("source", "") or source)
            hit_external_id = str(source_record.get("external_id", "") or external_id)
            if not hit_source or not hit_external_id:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO literature_search_hits(search_id,candidate_id,source,external_id,seen_at,metadata_json) VALUES (?,?,?,?,?,?)",
                (search_id, candidate_id, hit_source, hit_external_id, now, json.dumps(source_record, ensure_ascii=False)),
            )
        paper_pmid = str(item.get("pmid") or "").strip()
        paper_doi = str(item.get("doi") or "").strip().lower().replace("https://doi.org/", "")
        if paper_pmid or paper_doi:
            study_id = f"PMID:{paper_pmid}" if paper_pmid else f"DOI:{paper_doi}"
            conn.execute(
                "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(study_id) DO UPDATE SET "
                "pmid=COALESCE(NULLIF(excluded.pmid,''),studies.pmid), "
                "doi=COALESCE(NULLIF(excluded.doi,''),studies.doi), "
                "title=COALESCE(NULLIF(excluded.title,''),studies.title), "
                "journal=COALESCE(NULLIF(excluded.journal,''),studies.journal), "
                "year=COALESCE(NULLIF(excluded.year,''),studies.year), "
                "source_url=COALESCE(NULLIF(excluded.source_url,''),studies.source_url), "
                "updated_at=excluded.updated_at",
                (study_id, paper_pmid, paper_doi, item.get("title", ""), item.get("journal", ""), item.get("year", ""), item.get("abstract_url", "") or item.get("fulltext_url", ""), "discovered", now),
            )
    conn.execute("UPDATE literature_searches SET last_run_at=?,updated_at=? WHERE search_id=?", (now, now, search_id))
    conn.commit()
    conn.close()
    download_summary = {
        "requested_count": 0, "downloaded_count": 0, "skipped_count": 0,
        "unavailable_count": 0, "failed_count": 0, "downloaded": [],
        "unavailable": [], "failed": [],
    }
    if (download_open_access or download_abstract) and not cancelled and not paused:
        current_ids = [str(item.get("candidate_id", "")) for item in candidates if item.get("candidate_id")]
        download_summary = download_literature_candidates(
            search_id, current_ids, limit=max(1, len(current_ids)),
            include_abstract=bool(download_abstract),
            progress_callback=progress_callback,
            pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
        downloaded_rows = {
            str(row.get("candidate_id", "")): row
            for row in list_literature_candidates(search_id, "", max(1, len(current_ids)))
        }
        for item in candidates:
            updated = downloaded_rows.get(str(item.get("candidate_id", "")))
            if updated:
                item.update(updated)
        paused = paused or bool(download_summary.get("paused"))
    # Persist metadata labels in the backend as well as rendering them in the
    # GUI.  This keeps Agent searches, queued jobs and direct API callers
    # consistent; full-text labels added during download retain their
    # evidence IDs and are merged by the same unique constraint.
    for item in candidates:
        candidate_key = str(item.get("candidate_id", ""))
        if candidate_key:
            try:
                suggest_literature_labels(candidate_key, label_source="metadata_rule")
            except Exception as exc:
                _log_swallowed(f"harvest_literature: metadata label failed for {candidate_key}", exc)
    result = {"search_id": search_id, "query": query, "sources": selected,
              "source_record_count": source_record_count,
              "discovered_count": len(candidates), "new_count": new_count,
              "open_access_count": open_count, "candidates": candidates,
              "source_errors": source_errors,
              "download_summary": download_summary,
              "partial": bool(source_errors), "continued": bool(continue_search),
              "cancelled": bool(cancelled or (callable(cancel_callback) and cancel_callback())),
              "paused": bool(paused or (callable(pause_callback) and pause_callback())),
              "search_progress": dict(progress),
              "exhausted_sources": [source for source in selected if int(progress.get(f"{source}_exhausted", 0))]}
    if continue_search:
        existing_candidates = list_literature_candidates(search_id, "", 5000)
        result["all_candidates"] = (
            filter_unprocessed_literature_items(existing_candidates, profile_key)
            if only_unprocessed else existing_candidates
        )
    return result

def summarize_literature_processing(candidate_ids: list[str] | None = None,
                                    data_profile: str = "peptide_observation") -> dict[str, int]:
    states = get_literature_processing_states(candidate_ids, data_profile)
    summary = {"pending": 0, "running": 0, "completed": 0, "skipped": 0, "error": 0, "paused": 0, "cancelled": 0}
    for state in states.values():
        key = str(state.get("status") or "pending")
        summary[key] = summary.get(key, 0) + 1
    summary["total"] = len(states)
    # Keep these counters separate.  A normal "未处理" run only selects
    # pending rows; failed and skipped rows require an explicit retry mode.
    # ``unprocessed`` is retained for compatibility and now means genuinely
    # pending work instead of silently including retryable failures.
    summary["unprocessed"] = summary.get("pending", 0)
    summary["retryable"] = (
        summary.get("skipped", 0) + summary.get("error", 0)
        + summary.get("paused", 0) + summary.get("cancelled", 0)
    )
    return summary

def recover_interrupted_literature_processing(stale_minutes: int = 10) -> int:
    """Move stale running rows back to error so they can be retried safely."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max(1, int(stale_minutes)))).isoformat(timespec="seconds")
    conn = connect()
    cursor = conn.execute(
        "UPDATE literature_processing_state SET status='error',last_error=?,updated_at=? "
        "WHERE status='running' AND COALESCE(updated_at,'') < ?",
        ("上次批处理在运行中断开，可重试", utc_now(), cutoff),
    )
    conn.commit()
    count = int(cursor.rowcount)
    conn.close()
    return count

def _set_literature_processing_state(candidate_id: str, data_profile: str,
                                     search_id: str = "", status: str = "pending",
                                     run_id: str = "", proposal_count: int = 0,
                                     candidate_observation_ids: list[str] | None = None,
                                     error: str = "", increment_attempt: bool = False,
                                     started_at: str | None = None,
                                     finished_at: str | None = None) -> None:
    """Upsert the latest state while preserving prior run IDs and counts."""
    profile_key = literature_processing_profile(data_profile)
    candidate_key = str(candidate_id or "").strip()
    if not candidate_key:
        return
    now = utc_now()
    conn = connect()
    existing = conn.execute(
        "SELECT attempt_count,last_run_id,proposal_count,candidate_observation_ids,started_at FROM literature_processing_state WHERE candidate_id=? AND data_profile=?",
        (candidate_key, profile_key),
    ).fetchone()
    attempt_count = int(existing["attempt_count"] or 0) if existing else 0
    if increment_attempt:
        attempt_count += 1
    old_run_id = str(existing["last_run_id"] or "") if existing else ""
    old_proposal_count = int(existing["proposal_count"] or 0) if existing else 0
    old_observation_ids = str(existing["candidate_observation_ids"] or "[]") if existing else "[]"
    old_started_at = str(existing["started_at"] or "") if existing else ""
    observation_json = json.dumps(candidate_observation_ids or [], ensure_ascii=False) if candidate_observation_ids is not None else old_observation_ids
    conn.execute(
        """INSERT INTO literature_processing_state
        (processing_id,candidate_id,data_profile,search_id,status,last_run_id,attempt_count,
         proposal_count,candidate_observation_ids,last_error,started_at,finished_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(candidate_id,data_profile) DO UPDATE SET
          search_id=COALESCE(NULLIF(excluded.search_id,''),literature_processing_state.search_id),
          status=excluded.status,
          last_run_id=COALESCE(NULLIF(excluded.last_run_id,''),literature_processing_state.last_run_id),
          attempt_count=excluded.attempt_count,
          proposal_count=excluded.proposal_count,
          candidate_observation_ids=excluded.candidate_observation_ids,
          last_error=excluded.last_error,
          started_at=COALESCE(NULLIF(excluded.started_at,''),literature_processing_state.started_at),
          finished_at=excluded.finished_at,
          updated_at=excluded.updated_at""",
        (stable_id("litproc", f"{candidate_key}|{profile_key}"), candidate_key, profile_key,
         str(search_id or ""), status, str(run_id or old_run_id), attempt_count,
         int(proposal_count if proposal_count is not None else old_proposal_count), observation_json,
         str(error or ""), str(started_at or old_started_at), str(finished_at or ""), now),
    )
    conn.commit()
    conn.close()

def _set_literature_field_statuses(candidate_id: str, data_profile: str,
                                   statuses: dict[str, dict[str, Any]] | None = None,
                                   default_status: str = "not_processed") -> dict[str, Any]:
    """Persist field-level evidence coverage without changing formal records."""
    candidate_key = str(candidate_id or "").strip()
    profile = literature_data_profile(data_profile)
    fields = [str(field) for field in profile.get("fields", ())]
    if not candidate_key or not fields:
        return {"status": "unknown", "covered": 0, "total": 0, "fields": {}}
    incoming = statuses if isinstance(statuses, dict) else {}
    normalized: dict[str, dict[str, Any]] = {}
    for field in fields:
        item = incoming.get(field) if isinstance(incoming.get(field), dict) else {}
        status = str(item.get("status") or default_status).strip()
        if status not in LITERATURE_FIELD_STATUS_LABELS:
            status = default_status if default_status in LITERATURE_FIELD_STATUS_LABELS else "needs_review"
        evidence_ids = item.get("evidence_ids") if isinstance(item.get("evidence_ids"), list) else []
        normalized[field] = {
            "status": status,
            "value": item.get("value"),
            "evidence_ids": [str(value) for value in evidence_ids if str(value).strip()],
            "locator": str(item.get("locator") or ""),
            "rationale": str(item.get("rationale") or ""),
        }
    covered = sum(1 for item in normalized.values() if item["status"] == "candidate_evidence")
    inaccessible = all(item["status"] == "not_accessible" for item in normalized.values())
    abstract_only = all(item["status"] == "abstract_only" for item in normalized.values())
    failed = all(item["status"] == "failed" for item in normalized.values())
    if inaccessible:
        summary_status = "not_accessible"
    elif abstract_only:
        summary_status = "abstract_only"
    elif failed:
        summary_status = "failed"
    elif covered == len(fields):
        summary_status = "candidate_complete"
    elif covered:
        summary_status = "candidate_partial"
    elif any(item["status"] == "needs_review" for item in normalized.values()):
        summary_status = "needs_review"
    elif all(item["status"] == "not_processed" for item in normalized.values()):
        summary_status = "not_processed"
    else:
        summary_status = "no_candidate_evidence"
    payload = {
        "status": summary_status,
        "covered": covered,
        "total": len(fields),
        "fields": normalized,
    }
    now = utc_now()
    conn = connect()
    for field, item in normalized.items():
        conn.execute(
            """INSERT INTO literature_field_status
            (status_id,candidate_id,data_profile,field_name,status,value_json,evidence_ids,locator,rationale,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(candidate_id,data_profile,field_name) DO UPDATE SET
              status=excluded.status,value_json=excluded.value_json,evidence_ids=excluded.evidence_ids,
              locator=excluded.locator,rationale=excluded.rationale,updated_at=excluded.updated_at""",
            (stable_id("litfield", f"{candidate_key}|{profile['key']}|{field}"), candidate_key,
             profile["key"], field, item["status"], json.dumps(item.get("value"), ensure_ascii=False),
             json.dumps(item["evidence_ids"], ensure_ascii=False), item["locator"], item["rationale"], now),
        )
    conn.execute(
        "UPDATE literature_candidates SET evidence_coverage_status=?,evidence_coverage_count=?,evidence_coverage_total=?,evidence_coverage_json=? WHERE candidate_id=?",
        (summary_status, covered, len(fields), json.dumps(payload, ensure_ascii=False), candidate_key),
    )
    conn.commit()
    conn.close()
    return payload

def list_literature_candidates_for_processing(search_id: str = "",
                                              data_profile: str = "peptide_observation",
                                              processing_mode: str = "unprocessed",
                                              candidate_ids: list[str] | None = None,
                                              limit: int = 100000) -> list[dict[str, Any]]:
    """List the current processing scope with a profile-specific status."""
    profile_key = literature_processing_profile(data_profile)
    mode = str(processing_mode or "unprocessed").strip().lower()
    if mode not in {"unprocessed", "retry", "all"}:
        mode = "unprocessed"
    ids = [str(value).strip() for value in (candidate_ids or []) if str(value).strip()]
    conn = connect()
    clauses: list[str] = []
    params: list[Any] = [profile_key]
    if candidate_ids is not None:
        if not ids:
            conn.close()
            return []
        placeholders = ",".join("?" for _ in ids)
        clauses.append(f"c.candidate_id IN ({placeholders})")
        params.extend(ids)
    elif search_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM literature_search_hits h "
            "WHERE h.candidate_id=c.candidate_id AND h.search_id=?)"
        )
        params.append(search_id)
    if mode == "unprocessed":
        # "未处理" excludes only successful work. Pending, failed, skipped,
        # paused and user-cancelled papers remain eligible so a normal
        # incremental run can recover incomplete work without reprocessing
        # completed papers.
        clauses.append("(p.status IS NULL OR p.status IN ('pending','error','skipped','paused','cancelled'))")
    elif mode == "retry":
        clauses.append("p.status IN ('error','skipped','paused','cancelled')")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 100000)))
    rows = conn.execute(
        "SELECT c.*, COALESCE(p.status,'pending') AS profile_status, "
        "COALESCE(p.last_run_id,'') AS profile_last_run_id, "
        "COALESCE(p.proposal_count,0) AS profile_proposal_count, "
        "COALESCE(p.last_error,'') AS profile_last_error "
        "FROM literature_candidates c "
        "LEFT JOIN literature_processing_state p ON p.candidate_id=c.candidate_id AND p.data_profile=? "
        f"{where} ORDER BY c.year DESC, c.last_seen_at DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def _finalize_completed_literature_candidate(
    record: dict[str, Any], profile_key: str,
) -> dict[str, Any]:
    """Mark a completed paper and remove its local document cache.

    The candidate row is intentionally retained: discovery uses its stable ID
    to prevent future PubMed/Europe PMC searches from re-adding the paper.
    """
    cleanup = _cleanup_literature_cache(record)
    candidate_id = str(record.get("candidate_id") or "").strip()
    error_text = "; ".join(str(item) for item in cleanup.get("cleanup_errors", []) if str(item).strip())
    conn = connect()
    conn.execute(
        "UPDATE literature_candidates SET status='extracted',extraction_status='completed',"
        "download_status=?,downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,"
        "fulltext_status='processed',last_error=? WHERE candidate_id=?",
        (
            str(cleanup.get("download_status") or "deleted"),
            str(cleanup.get("downloaded_path") or ""),
            "" if not error_text else str(record.get("downloaded_sha256") or ""),
            0 if not error_text else int(record.get("downloaded_bytes") or 0),
            error_text,
            candidate_id,
        ),
    )
    conn.commit()
    conn.close()
    cleanup["candidate_id"] = candidate_id
    cleanup["data_profile"] = profile_key
    return cleanup

def filter_literature_candidates(search_id: str = "", sources: list[str] | None = None,
                                 journal: str = "", open_access: bool | None = None,
                                 labels: list[str] | None = None, label_mode: str = "any",
                                 confirmed_only: bool = True, limit: int = 5000,
                                 ai_confidence_min: str = "", evidence_strength_min: str = "",
                                 locator_statuses: list[str] | None = None,
                                 include_metadata: bool = True) -> list[dict[str, Any]]:
    """Filter literature first; labels are applied across namespaces as AND and within a namespace by mode."""
    conn = connect()
    clauses, params = [], []
    if search_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM literature_search_hits h "
            "WHERE h.candidate_id=c.candidate_id AND h.search_id=?)"
        )
        params.append(search_id)
    if sources:
        placeholders = ",".join("?" for _ in sources)
        clauses.append(f"c.source IN ({placeholders})")
        params.extend(sources)
    if journal:
        clauses.append("lower(c.journal) LIKE ?")
        params.append(f"%{journal.lower()}%")
    if open_access is not None:
        clauses.append("c.open_access=?")
        params.append(int(open_access))
    requested = [str(item).strip() for item in (labels or []) if str(item).strip()]
    if requested:
        mode = "all" if str(label_mode).lower() == "all" else "any"
        status_clause = "" if not confirmed_only else " AND a.review_status IN ('confirmed','confirmed_metadata')"
        confidence_rank = {"weak": 1, "medium": 2, "strong": 3}
        ai_min = confidence_rank.get(str(ai_confidence_min or "").lower(), 0)
        evidence_min = confidence_rank.get(str(evidence_strength_min or "").lower(), 0)
        locator_values = [str(item).strip() for item in (locator_statuses or []) if str(item).strip()]
        assignment_extra = ""
        assignment_extra_params: list[str] = []
        if ai_min:
            allowed = [key for key, value in confidence_rank.items() if value >= ai_min]
            assignment_extra += " AND a.ai_confidence IN (" + ",".join("?" for _ in allowed) + ")"
            assignment_extra_params.extend(allowed)
        if evidence_min:
            allowed = [key for key, value in confidence_rank.items() if value >= evidence_min]
            assignment_extra += " AND a.evidence_strength IN (" + ",".join("?" for _ in allowed) + ")"
            assignment_extra_params.extend(allowed)
        if locator_values:
            assignment_extra += " AND a.locator_status IN (" + ",".join("?" for _ in locator_values) + ")"
            assignment_extra_params.extend(locator_values)
        if not include_metadata:
            assignment_extra += " AND a.locator_status <> 'metadata'"
        groups: dict[str, list[str]] = {}
        for label in requested:
            groups.setdefault(LITERATURE_LABEL_NAMESPACES.get(label, "other"), []).append(label)
        for group_labels in groups.values():
            if mode == "all":
                for label in group_labels:
                    clauses.append(f"EXISTS (SELECT 1 FROM label_assignments a JOIN label_definitions d ON d.label_id=a.label_id WHERE a.subject_type='literature_candidate' AND a.subject_id=c.candidate_id AND d.label_key=?{status_clause}{assignment_extra})")
                    params.append(label)
                    params.extend(assignment_extra_params)
            else:
                placeholders = ",".join("?" for _ in group_labels)
                clauses.append(f"EXISTS (SELECT 1 FROM label_assignments a JOIN label_definitions d ON d.label_id=a.label_id WHERE a.subject_type='literature_candidate' AND a.subject_id=c.candidate_id AND d.label_key IN ({placeholders}){status_clause}{assignment_extra})")
                params.extend(group_labels)
                params.extend(assignment_extra_params)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 100000)))
    rows = conn.execute(f"SELECT c.* FROM literature_candidates c {where} ORDER BY c.year DESC, c.last_seen_at DESC LIMIT ?", tuple(params)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def queue_literature_candidates(candidate_ids: list[str], actor: str = "gui_user") -> int:
    ids = [str(value).strip() for value in candidate_ids if str(value).strip()]
    if not ids:
        return 0
    conn = connect()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT candidate_id,status FROM literature_candidates WHERE candidate_id IN ({placeholders})",
        tuple(ids),
    ).fetchall()
    cursor = conn.execute(
        f"UPDATE literature_candidates SET selected_for_review=1,status='selected' WHERE candidate_id IN ({placeholders})",
        tuple(ids),
    )
    for row in rows:
        conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("audit", f"literature_queue|{row['candidate_id']}|{time.time_ns()}"),
             "literature_candidate", row["candidate_id"], "status", row["status"],
             "selected", "加入论文待确认组", "[]", "", actor, utc_now()),
        )
    conn.commit()
    count = int(cursor.rowcount)
    conn.close()
    return count

def extract_literature_candidates(search_id: str, mode: str = "candidate",
                                 provider_name: str = "openai", model: str | None = None,
                                 base_url: str | None = None, protocol: str | None = None,
                                 reasoning_effort: str | None = None,
                                 limit: int = 100000, include_abstract: bool = True,
                                 retry_errors: bool = True,
                                 retry_skipped: bool | None = None,
                                 data_profile: str = "peptide_observation",
                                 processing_mode: str = "unprocessed",
                                 candidate_ids: list[str] | None = None,
                                 progress_callback: Any | None = None,
                                 chunk_size: int = 10,
                                 pause_callback: Any | None = None,
                                 cancel_callback: Any | None = None) -> dict[str, Any]:
    """Batch extract one profile while preserving every previous run.

    The paper table is the scope boundary.  ``candidate_ids`` is used for
    selected rows; otherwise ``search_id`` identifies the currently displayed
    search result set.  Profile state is kept separately from the legacy
    whole-paper extraction columns, so the same paper can be processed once
    for each collection goal and can be reprocessed without overwriting old
    proposals or candidate observations.
    """
    profile = literature_data_profile(data_profile)
    profile_key = str(profile["key"])
    mode_key = str(processing_mode or "unprocessed").strip().lower()
    if mode_key not in {"unprocessed", "retry", "all"}:
        mode_key = "unprocessed"
    batch_limit = max(1, min(int(limit), 100000))
    processing_chunk_size = max(1, min(int(chunk_size), 1000))
    allow_skipped_retry = (mode_key in {"unprocessed", "retry"}) if retry_skipped is None else bool(retry_skipped)
    recover_interrupted_literature_processing()
    rows = list_literature_candidates_for_processing(
        search_id=search_id,
        data_profile=profile_key,
        processing_mode=mode_key,
        candidate_ids=candidate_ids,
        limit=batch_limit,
    )
    # Re-check the profile state immediately before work starts.  The GUI can
    # pass an explicit selection captured before a previous worker committed
    # its state; an unprocessed run must never re-enter a completed paper.
    # Keeping this guard in the backend also protects callers that do not use
    # the desktop page.
    if mode_key == "unprocessed":
        rows = [
            row for row in rows
            if str(row.get("profile_status") or "pending").strip().lower() in {"pending", "error", "skipped", "paused", "cancelled", ""}
        ]
    elif mode_key == "retry":
        rows = [
            row for row in rows
            if str(row.get("profile_status") or "pending").strip().lower() in {"error", "skipped", "paused", "cancelled"}
        ]
    # ``retry_errors`` is retained for API compatibility. It only controls
    # whether error rows are allowed after the explicit processing-mode
    # filter; normal ``unprocessed`` runs have already excluded all error and
    # skipped rows above.
    if not retry_errors:
        rows = [row for row in rows if str(row.get("profile_status") or "pending") != "error"]
    retry_count = sum(1 for row in rows if str(row.get("profile_status") or "pending") in {"error", "skipped"})
    reprocessed_count = sum(1 for row in rows if str(row.get("profile_status") or "pending") == "completed")
    processed: list[dict[str, Any]] = []
    skipped = 0
    skipped_details: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    progress_events: list[dict[str, Any]] = []
    task_status = "completed"
    stop_position = len(rows)

    def report(event: str, current: int, row: dict[str, Any] | None = None,
               status: str = "", message: str = "", **extra: Any) -> None:
        item = row or {}
        payload = {
            "event": event,
            "data_profile": profile_key,
            "data_profile_label": str(profile["label"]),
            "processing_mode": mode_key,
            "current": int(current),
            "total": len(rows),
            "candidate_id": str(item.get("candidate_id", "")),
            "pmid": str(item.get("pmid", "")),
            "doi": str(item.get("doi", "")),
            "title": str(item.get("title", "")),
            "status": status,
            "download_status": str(item.get("download_status", "")),
            "extraction_status": str(item.get("profile_status") or "pending"),
            "message": message,
            **extra,
        }
        progress_events.append(payload)
        if callable(progress_callback):
            try:
                progress_callback(payload)
            except Exception:
                pass

    report("started", 0, message=f"准备处理 {len(rows)} 篇论文的{profile['label']}数据")
    for position, row in enumerate(rows, start=1):
        if callable(cancel_callback) and cancel_callback():
            task_status = "cancelled"
            stop_position = position - 1
            report("cancelled", position - 1, row, "cancelled", "已停止，未开始的论文保留为可重试状态")
            break
        if callable(pause_callback) and pause_callback():
            task_status = "paused"
            stop_position = position - 1
            report("paused", position - 1, row, "paused", "已暂停，未开始的论文保留为可继续处理状态")
            break
        if (position - 1) % processing_chunk_size == 0:
            if position > 1:
                report(
                    "batch_completed", position - 1, row, "running",
                    f"第 {(position - 1) // processing_chunk_size} 批完成",
                    batch_number=(position - 1) // processing_chunk_size,
                    chunk_size=processing_chunk_size,
                    processed_count=len(processed), skipped_count=skipped, failed_count=len(failed),
                )
            report(
                "batch_started", position - 1, row, "running",
                f"开始第 {(position - 1) // processing_chunk_size + 1} 批（最多 {processing_chunk_size} 篇）",
                batch_number=(position - 1) // processing_chunk_size + 1,
                chunk_size=processing_chunk_size,
            )
        candidate_key = str(row.get("candidate_id", ""))
        old_status = str(row.get("profile_status") or "pending")
        previous_run_id = str(row.get("profile_last_run_id") or "")
        if old_status == "skipped" and not allow_skipped_retry:
            skipped += 1
            skipped_details.append({"candidate_id": candidate_key, "reason": "已跳过记录未选择重试模式"})
            _set_literature_processing_state(candidate_key, profile_key, search_id, "skipped", error="摘要处理未开启")
            report("skipped", position, row, "skipped", "摘要处理未开启，跳过该篇")
            continue
        started_at = utc_now()
        _set_literature_processing_state(
            candidate_key, profile_key, search_id, "running", increment_attempt=True,
            started_at=started_at, finished_at="", error="",
        )
        _set_literature_field_statuses(candidate_key, profile_key, default_status="not_processed")
        report("running", position, row, "running", "正在下载并抽取")
        try:
            downloaded = download_literature_candidate(
                candidate_key,
                include_abstract=include_abstract,
                force=False,
                cancel_callback=cancel_callback,
            )
            downloaded_path = str(downloaded.get("downloaded_path") or "")
            current_download_status = str(downloaded.get("download_status") or row.get("download_status") or "")
            row["download_status"] = current_download_status
            if current_download_status == "cancelled" or (callable(cancel_callback) and cancel_callback()):
                cancel_reason = str(downloaded.get("last_error") or "用户请求停止当前下载")
                _set_literature_processing_state(
                    candidate_key, profile_key, search_id, "cancelled", error=cancel_reason,
                    finished_at="",
                )
                conn = connect()
                conn.execute(
                    "UPDATE literature_candidates SET last_error=? WHERE candidate_id=?",
                    (cancel_reason, candidate_key),
                )
                conn.commit()
                conn.close()
                task_status = "cancelled"
                stop_position = position - 1
                report("cancelled", position, row, "cancelled", "已停止当前下载；当前论文和未开始论文保留为可继续处理状态")
                break
            if current_download_status not in {"downloaded", "cached"} or not downloaded_path:
                download_error = str(downloaded.get("last_error") or "没有获得可处理的本地文件")
                if current_download_status == "unavailable":
                    _set_literature_field_statuses(candidate_key, profile_key, default_status="not_accessible")
                    report("skipped", position, row, "skipped", download_error)
                    conn = connect()
                    if profile_key == "tcr_pmhc":
                        conn.execute(
                            "UPDATE literature_candidates SET fulltext_status='unavailable',extraction_status='skipped',last_error=? WHERE candidate_id=?",
                            (download_error, candidate_key),
                        )
                    else:
                        conn.execute("UPDATE literature_candidates SET last_error=? WHERE candidate_id=?", (download_error, candidate_key))
                    conn.commit()
                    conn.close()
                    _set_literature_processing_state(candidate_key, profile_key, search_id, "skipped", error=download_error, finished_at=utc_now())
                    skipped += 1
                    skipped_details.append({"candidate_id": candidate_key, "pmid": row.get("pmid", ""), "doi": row.get("doi", ""), "reason": download_error})
                    continue
                report("error", position, row, "error", f"下载失败：{download_error}")
                _set_literature_field_statuses(candidate_key, profile_key, default_status="failed")
                _set_literature_processing_state(
                    candidate_key, profile_key, search_id, "error", error=download_error,
                    finished_at=utc_now(),
                )
                conn = connect()
                if profile_key == "tcr_pmhc":
                    conn.execute(
                        "UPDATE literature_candidates SET status='error',extraction_status='error',fulltext_status='unavailable',last_error=? WHERE candidate_id=?",
                        (download_error, candidate_key),
                    )
                else:
                    conn.execute("UPDATE literature_candidates SET last_error=? WHERE candidate_id=?", (download_error, candidate_key))
                conn.commit()
                conn.close()
                failed.append({"candidate_id": candidate_key, "pmid": row.get("pmid", ""), "doi": row.get("doi", ""), "error": download_error})
                continue
            source_url = downloaded_path
            cache_hit = current_download_status == "cached"
            report(
                "cached" if cache_hit else "downloaded",
                position,
                row,
                current_download_status,
                "使用本地缓存（未重新下载）" if cache_hit else "来源下载完成",
                cache_hit=cache_hit,
            )
            conn = connect()
            abstract_only = str(downloaded.get("fulltext_status") or "") == "abstract_downloaded"
            if profile_key == "tcr_pmhc":
                conn.execute(
                    "UPDATE literature_candidates SET status='extracting',extraction_status='running',last_error='',fulltext_status=? WHERE candidate_id=?",
                    ("abstract_only" if abstract_only else "open", candidate_key),
                )
            else:
                conn.execute("UPDATE literature_candidates SET last_error='' WHERE candidate_id=?", (candidate_key,))
            conn.commit()
            conn.close()
            study_id = f"PMID:{row['pmid']}" if row.get("pmid") else f"DOI:{row.get('doi') or row['external_id']}"
            evidence_tags = ["evidence_unclear"] if abstract_only else []
            report(
                "extracting", position, row, "running",
                "全文已就绪，正在调用模型抽取字段；此阶段不会重新下载论文",
                cache_hit=cache_hit,
            )
            heartbeat_stop = threading.Event()
            heartbeat_thread = None
            if callable(progress_callback):
                def emit_extraction_heartbeat() -> None:
                    while not heartbeat_stop.wait(15):
                        report(
                            "extracting_wait", position, row, "running",
                            "模型请求已发送，正在等待服务商返回；不会因本地计时自动中断，可使用暂停按钮停止",
                            cache_hit=cache_hit,
                        )
                heartbeat_thread = threading.Thread(
                    target=emit_extraction_heartbeat,
                    name=f"tcr-pmhc-extract-heartbeat-{candidate_key}",
                    daemon=True,
                )
                heartbeat_thread.start()
            try:
                result = extract_candidate_fields_from_document(
                    source_url, study_id, mode, provider_name, model, base_url,
                    protocol=protocol, evidence_tags=evidence_tags,
                    reasoning_effort=reasoning_effort, data_profile=profile_key,
                    progress_callback=progress_callback,
                    # Both pause and stop are cooperative controls.  The
                    # provider receives them too, so an explicit pause can
                    # interrupt the current in-flight SDK request.
                    pause_callback=pause_callback,
                    cancel_callback=cancel_callback,
                    resume_run_id=previous_run_id if old_status == "paused" else None,
                )
            finally:
                heartbeat_stop.set()
                if heartbeat_thread is not None:
                    heartbeat_thread.join(timeout=1)
            if isinstance(result, dict) and (
                str(result.get("status") or "").lower() == "cancelled"
                or bool(result.get("cancelled"))
            ):
                run_id = str(result.get("run_id") or previous_run_id or "")
                cancel_reason = str(result.get("cancel_reason") or "用户请求停止，已保留此前完成的阶段和证据。")
                _set_literature_processing_state(
                    candidate_key, profile_key, search_id, "cancelled", run_id=run_id,
                    proposal_count=len(result.get("proposal_ids") or []),
                    candidate_observation_ids=result.get("candidate_observation_ids") or [],
                    error=cancel_reason, finished_at="",
                )
                conn = connect()
                if profile_key == "tcr_pmhc":
                    conn.execute(
                        "UPDATE literature_candidates SET status='cancelled',extraction_status='cancelled',last_error=? WHERE candidate_id=?",
                        (cancel_reason, candidate_key),
                    )
                else:
                    conn.execute("UPDATE literature_candidates SET last_error=? WHERE candidate_id=?", (cancel_reason, candidate_key))
                conn.commit()
                conn.close()
                task_status = "cancelled"
                stop_position = position - 1
                report(
                    "cancelled", position, row, "cancelled", cancel_reason,
                    run_id=run_id, candidate_observation_ids=result.get("candidate_observation_ids") or [],
                )
                break
            if isinstance(result, dict) and (result.get("status") == "paused" or result.get("auto_paused")):
                run_id = str(result.get("run_id") or previous_run_id or "")
                pause_reason = str(result.get("pause_reason") or "模型连续 5 次超时，任务已自动暂停；原文证据和此前完成结果已保留。")
                _set_literature_processing_state(
                    candidate_key, profile_key, search_id, "paused", run_id=run_id,
                    proposal_count=len(result.get("proposal_ids") or []),
                    candidate_observation_ids=result.get("candidate_observation_ids") or [],
                    error=pause_reason, finished_at="",
                )
                conn = connect()
                if profile_key == "tcr_pmhc":
                    conn.execute(
                        "UPDATE literature_candidates SET status='paused',extraction_status='paused',last_error=? WHERE candidate_id=?",
                        (pause_reason, candidate_key),
                    )
                else:
                    conn.execute("UPDATE literature_candidates SET last_error=? WHERE candidate_id=?", (pause_reason, candidate_key))
                conn.commit()
                conn.close()
                task_status = "paused"
                stop_position = position - 1
                report(
                    "paused", position, row, "paused", pause_reason,
                    run_id=run_id, timeout_reconnect_limit=result.get("timeout_reconnect_limit", 5),
                )
                break
            try:
                suggest_literature_labels_from_text(
                    candidate_key,
                    str((fetch_article_fulltext(source_url, max_chars=None).get("text") or "")),
                    result.get("evidence", []), label_source="fulltext_rule",
                    downloaded=bool(downloaded_path),
                )
            except Exception as exc:
                _log_swallowed(f"extract_literature_candidates: fulltext label failed for {candidate_key}", exc)
            run_id = str(result.get("run_id") or "")
            proposal_ids = result.get("proposal_ids", []) if isinstance(result.get("proposal_ids"), list) else []
            new_label_proposal_ids = result.get("new_label_proposal_ids", []) if isinstance(result.get("new_label_proposal_ids"), list) else []
            observation_ids = result.get("candidate_observation_ids", []) if isinstance(result.get("candidate_observation_ids"), list) else []
            proposed_fields: dict[str, dict[str, Any]] = {}
            for proposal in result.get("proposals", []) if isinstance(result.get("proposals"), list) else []:
                if not isinstance(proposal, dict):
                    continue
                field_name = str(proposal.get("field_name") or "").strip()
                if not field_name or field_name in proposed_fields:
                    continue
                proposed_fields[field_name] = {
                    "status": "candidate_evidence" if proposal.get("evidence_ids") else "needs_review",
                    "value": proposal.get("proposed_value"),
                    "evidence_ids": proposal.get("evidence_ids") if isinstance(proposal.get("evidence_ids"), list) else [],
                    "locator": proposal.get("locator", ""),
                    "rationale": proposal.get("rationale", ""),
                }
            field_statuses = {}
            for field_name in profile.get("fields", ()):
                if field_name in proposed_fields:
                    field_statuses[field_name] = proposed_fields[field_name]
                elif abstract_only:
                    field_statuses[field_name] = {
                        "status": "abstract_only",
                        "rationale": "当前输入仅包含摘要，不能证明全文中不存在该字段。",
                    }
                elif result.get("evidence_truncated"):
                    field_statuses[field_name] = {
                        "status": "needs_review",
                        "rationale": "正文证据超过本轮处理上限，未覆盖全文。",
                    }
                else:
                    field_statuses[field_name] = {
                        "status": "not_found_in_processed_text",
                        "rationale": "在已处理正文中未形成带定位的候选提案。",
                    }
            coverage = _set_literature_field_statuses(candidate_key, profile_key, field_statuses)
            _set_literature_processing_state(
                candidate_key, profile_key, search_id, "completed", run_id=run_id,
                proposal_count=len(proposal_ids), candidate_observation_ids=observation_ids,
                finished_at=utc_now(), error="",
            )
            # The evidence rows and candidate observations are now durable.
            # Mark every profile as completed and remove only the downloaded
            # paper cache; keep the candidate row so discovery deduplicates it.
            finalized = _finalize_completed_literature_candidate(
                {**row, **downloaded, "candidate_id": candidate_key}, profile_key,
            )
            current_download_status = str(
                finalized.get("download_status") or current_download_status or "deleted"
            )
            row["download_status"] = current_download_status
            processed.append({"candidate_id": candidate_key, "run_id": run_id,
                              "previous_run_id": previous_run_id,
                              "proposal_count": len(proposal_ids),
                              "new_label_proposal_count": len(new_label_proposal_ids),
                              "new_label_proposal_ids": new_label_proposal_ids,
                              "candidate_observation_ids": observation_ids,
                              "data_profile": profile_key,
                              "evidence_coverage": coverage,
                              "download_cleanup": finalized})
            completion_message = "抽取完成，已删除本地论文缓存"
            if current_download_status == "cleanup_failed":
                completion_message = "抽取完成，但本地论文缓存未能全部删除"
            report("completed", position, row, "completed", completion_message,
                   proposal_count=len(proposal_ids), run_id=run_id,
                   new_label_proposal_count=len(new_label_proposal_ids),
                   previous_run_id=previous_run_id,
                   candidate_observation_ids=observation_ids,
                   download_status=current_download_status,
                   download_cleanup=finalized,
                   evidence_coverage=coverage)
        except Exception as exc:
            error_text = str(exc)
            _set_literature_processing_state(
                candidate_key, profile_key, search_id, "error", error=error_text,
                finished_at=utc_now(),
            )
            _set_literature_field_statuses(candidate_key, profile_key, default_status="failed")
            conn = connect()
            if profile_key == "tcr_pmhc":
                conn.execute("UPDATE literature_candidates SET status='error',extraction_status='error',last_error=? WHERE candidate_id=?", (error_text, candidate_key))
            else:
                conn.execute("UPDATE literature_candidates SET last_error=? WHERE candidate_id=?", (error_text, candidate_key))
            conn.commit()
            conn.close()
            failed.append({"candidate_id": candidate_key, "pmid": row.get("pmid", ""), "doi": row.get("doi", ""), "error": error_text})
            report("error", position, row, "error", error_text[:500])
    if task_status == "completed" and rows:
        report(
            "batch_completed", len(rows), rows[-1], "running",
            f"第 {(len(rows) - 1) // processing_chunk_size + 1} 批完成",
            batch_number=(len(rows) - 1) // processing_chunk_size + 1,
            chunk_size=processing_chunk_size,
            processed_count=len(processed), skipped_count=skipped, failed_count=len(failed),
        )
    processing_summary = summarize_literature_processing(
        [str(row.get("candidate_id")) for row in rows], profile_key,
    )
    return {
        "search_id": search_id,
        "data_profile": profile_key,
        "data_profile_label": str(profile["label"]),
        "processing_mode": mode_key,
        "status": task_status,
        "chunk_size": processing_chunk_size,
        "selected_count": len(rows),
        "retry_count": retry_count,
        "reprocessed_count": reprocessed_count,
        "processed_count": len(processed),
        "skipped_count": skipped,
        "skipped_details": skipped_details,
        "failed_count": len(failed),
        "processing_summary": processing_summary,
        # Compatibility for older Agent summaries that used this name.
        "already_extracted_count": int(processing_summary.get("completed", 0)),
        "processed": processed,
        "failed": failed,
        "remaining_candidate_ids": [
            str(item.get("candidate_id", "")) for item in rows[max(0, stop_position):]
            if item.get("candidate_id")
        ] if task_status in {"paused", "cancelled"} else [],
        "progress_events": progress_events,
    }

def list_studies(journal: str = "", limit: int = 500) -> list[dict[str, Any]]:
    """List stored paper studies, optionally filtered by journal name."""
    conn = connect()
    if journal.strip():
        rows = conn.execute(
            "SELECT * FROM studies WHERE lower(journal) LIKE ? ORDER BY journal, year DESC, pmid LIMIT ?",
            (f"%{journal.strip().lower()}%", max(1, limit)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM studies ORDER BY journal, year DESC, pmid LIMIT ?", (max(1, limit),)
        ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def register_document_agent_session(session_id: str, source: str, study_id: str = "") -> dict[str, Any]:
    """Register document metadata before the model starts its read loop."""
    session = _document_agent_session(session_id, source)
    session["study_id"] = str(study_id or "")
    return session

def _document_agent_read_payload(arguments: dict[str, Any], *, search: bool = False) -> dict[str, Any]:
    session = _document_agent_session(
        str(arguments.get("session_id") or ""), str(arguments.get("path_or_url") or ""),
    )
    pages = session.get("pages", []) if isinstance(session.get("pages"), list) else []
    query = str(arguments.get("query") or "").strip()
    try:
        max_chars = max(1000, min(int(arguments.get("max_chars") or 16000), 24000))
    except (TypeError, ValueError):
        max_chars = 16000
    try:
        page_start = max(1, int(arguments.get("page_start") or 1))
    except (TypeError, ValueError):
        page_start = 1
    try:
        page_end = max(page_start, int(arguments.get("page_end") or page_start))
    except (TypeError, ValueError):
        page_end = page_start
    selected: list[dict[str, Any]] = []
    if search and query:
        terms = [item.casefold() for item in re.split(r"\s+", query) if item.strip()]
        for page_number, page in enumerate(pages, start=1):
            text = str(page.get("text") or "")
            lowered = text.casefold()
            positions = [lowered.find(term) for term in terms if term and lowered.find(term) >= 0]
            if not positions:
                continue
            center = min(positions)
            start = max(0, center - 900)
            selected.append({
                "page": page_number, "locator": str(page.get("locator") or f"page {page_number}"),
                "text": text[start:start + min(3600, max_chars)],
            })
            if sum(len(str(item.get("text") or "")) for item in selected) >= max_chars:
                break
    else:
        for page_number in range(page_start, min(page_end, len(pages)) + 1):
            page = pages[page_number - 1]
            selected.append({
                "page": page_number, "locator": str(page.get("locator") or f"page {page_number}"),
                "text": str(page.get("text") or ""),
            })
            if sum(len(str(item.get("text") or "")) for item in selected) >= max_chars:
                break
    evidence: list[dict[str, Any]] = []
    for item in selected:
        quote = str(item.get("text") or "").strip()[:max_chars]
        locator = str(item.get("locator") or f"page {item.get('page')}")
        evidence_id = save_evidence(
            str(session.get("study_id") or "") or None, "agent_document_read",
            str(session.get("source") or ""), "", locator, quote,
            str(arguments.get("agent_run_id") or ""), [],
        )
        evidence.append({"evidence_id": evidence_id, "locator": locator, "quote": quote})
    return {
        "session_id": str(session.get("session_id") or ""),
        "source": str(session.get("source") or ""),
        "page_count": len(pages), "pages": selected, "evidence": evidence,
        "query": query, "message": f"已读取 {len(selected)} 个论文片段；证据已保存。",
    }

def mark_proposals_published(run_id: str, proposal_ids: list[str]) -> None:
    """Mark candidates as published after the audited write succeeds."""
    if not proposal_ids:
        return
    conn = connect()
    placeholders = ",".join("?" for _ in proposal_ids)
    conn.execute(
        f"UPDATE field_proposals SET status='published' WHERE run_id=? AND proposal_id IN ({placeholders})",
        (run_id, *proposal_ids),
    )
    conn.commit()
    conn.close()

def _resolve_pair_from_text(query: str) -> tuple[str, list[dict[str, str]]]:
    """Resolve ordinary-language search text to one pair group when possible."""
    rows = search_all_records(query, limit=200)
    groups: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        pair_key = str(row.get("dedup_pair_key", ""))
        if pair_key:
            groups.setdefault(pair_key, []).append(row)
    if len(groups) != 1:
        return "", rows
    pair_key, matched = next(iter(groups.items()))
    return pair_key, get_pair_group(pair_key, limit=1000) or matched

def run_natural_language_plan(instruction: str, provider_name: str = "openai",
                              model: str | None = None, base_url: str | None = None,
                              protocol: str | None = None,
                              reasoning_effort: str | None = None,
                              session_context: dict[str, Any] | None = None,
                              conversation: list[dict[str, str]] | None = None,
                              progress_callback=None,
                              pause_callback=None,
                              cancel_callback=None) -> dict[str, Any]:
    """Create a structured, approval-gated plan without executing work tools."""
    if not str(instruction or "").strip():
        return {"status": "needs_review", "message": "请先描述要完成的任务。", "needs_review": True}
    _emit_agent_event(progress_callback, {"stage": "plan", "title": "进入计划模式", "detail": "只生成计划，不执行检索、抽取或写入", "status": "running"})
    provider = provider_from_name(
        provider_name, base_url=base_url, protocol=protocol,
        reasoning_effort=reasoning_effort,
    )
    if not isinstance(provider, OpenAIProvider):
        raise ValueError("计划模式需要 OpenAI 兼容 Provider")
    provider.set_control_callbacks(pause_callback, cancel_callback)
    model_name = model or default_model_for_provider(provider_name)
    run_id = create_run("plan", "plan", provider.name, model_name, instruction)
    try:
        _emit_agent_event(progress_callback, {"stage": "model_request", "title": "请求模型生成计划", "detail": f"{provider_name} · {model_name}", "status": "running", "run_id": run_id})
        route = provider.plan(str(instruction).strip(), model_name, conversation=conversation)
        # Preserve the current conversation's search target for follow-up
        # plans such as "把这些加入待确认组".  The values are local metadata,
        # not model-generated identifiers, and are only copied into the
        # allow-listed route fields.
        context = session_context if isinstance(session_context, dict) else {}
        local_hint = infer_local_route(str(instruction).strip(), context)
        if isinstance(local_hint, dict) and local_hint.get("task_type") in {
            "search_all", "filter_literature", "queue_literature", "extract_literature",
        }:
            route["task_type"] = local_hint["task_type"]
            if local_hint.get("search_id"):
                route["search_id"] = local_hint["search_id"]
            route["rationale"] = local_hint.get("rationale", route.get("rationale", ""))
        local_context = _read_plan_context()
        prompt = (
            "请为下面的科研工作台任务制定 Codex 风格的可执行计划。当前只做计划，允许参考所给的"
            "本地元数据摘要，但绝不读取论文原文、执行网络检索、调用工作工具、写入正式数据或进行审核操作。"
            "计划确认后每一步会交给通用 Agent（具备网页检索、文件读写、表格/文档读取、报告/图表导出、脚本运行及领域工具）执行，"
            "因此 title 和 detail 必须写成自包含、可直接照做的自然语言说明，明确每一步要产出什么。"
            "只输出 JSON，不要 Markdown 代码块。JSON 必须包含："
            "summary（任务理解）、steps（数组；每项含 id、title、detail、action、arguments、depends_on、inputs、outputs、requires_review）。"
            "action 只作为步骤类型标签（执行时供通用 Agent 选择工具参考），只能是 search_all、search_literature、literature_pipeline、filter_literature、queue_literature、extract_literature、search_local、compare_observations、find_tumor_antigens、"
            "extract_candidate_fields、propose_score_components、list_labels、list_label_assignments、list_evidence、list_studies、list_tasks、list_candidates、list_proposals、list_scores、list_import_batches、list_import_records、list_plans、general_question、inspect_local、review_checkpoint，或 review_action 及其受控子动作；"
            "review_action 必须在 arguments.action 中明确填写 preview_import、import_file、review_import、publish_import、merge_pair_evidence、"
            "review_candidate_observation、confirm_candidate_classification、publish_candidate_observation、approve_field_proposal、publish_field_proposal、"
            "approve_score、publish_score、review_label_assignment、review_new_label、pause_plan、resume_plan、cancel_plan、execute_plan、"
            "approve_task、run_task、pause_task、resume_task、cancel_task、export_audit_report、export_database_release、rollback、"
            "approve_all_reviews、publish_all_reviews、save_label_definition、toggle_label_definition 或 save_label_assignment；"
            "没有实际执行动作的步骤使用 inspect_local 或 review_checkpoint，不能把自由文本当作 action。"
            "arguments 必须是结构化 JSON 参数，不能在执行时依赖重新猜测步骤文字。"
            "evidence_requirements（证据要求数组）、review_points（人工确认节点数组）、risks（风险数组）。"
            "步骤要可操作、顺序明确，并区分只读检查、模型分析、候选保存和正式发布。使用中文。\n\n"
            f"用户任务：{str(instruction).strip()}\n"
            f"已识别路由：{json.dumps(route, ensure_ascii=False)}\n"
            f"本地元数据摘要：{json.dumps(local_context, ensure_ascii=False)}"
        )
        plan_text = provider.answer(prompt, model_name, conversation=conversation)
        if provider.last_reasoning_summary:
            _emit_agent_event(progress_callback, {
                "stage": "reasoning", "title": "思考摘要",
                "detail": provider.last_reasoning_summary[:1200], "status": "completed", "run_id": run_id,
            })
        _emit_agent_event(progress_callback, {"stage": "plan", "title": "模型已返回计划", "detail": "正在校验结构化步骤", "status": "completed", "run_id": run_id})
    except ModelRequestPaused as exc:
        cancelled = callable(cancel_callback) and cancel_callback()
        result = {
            "status": "cancelled" if cancelled else "paused",
            "message": "用户已停止计划生成。" if cancelled else "用户已暂停计划生成。",
            "needs_review": True, "run_id": run_id,
        }
        finish_run(run_id, result["status"], result, str(exc))
        _emit_agent_event(progress_callback, {
            "stage": "cancelled" if cancelled else "paused",
            "title": "计划生成已停止" if cancelled else "计划生成已暂停",
            "detail": result["message"], "status": result["status"], "run_id": run_id,
        })
        return result
    except Exception as exc:
        finish_run(run_id, "failed", error=str(exc))
        raise
    try:
        plan = _normalise_plan_steps(_parse_execution_plan(plan_text), route)
        _validate_execution_plan(plan)
    except Exception as exc:
        result = {
            "status": "invalid_plan",
            "message": f"模型返回的计划未通过结构校验：{exc}",
            "needs_review": True,
            "run_id": run_id,
            "execution_route": route,
        }
        finish_run(run_id, "failed", result, str(exc))
        _emit_agent_event(progress_callback, {
            "stage": "plan_validation", "title": "计划校验失败",
            "detail": result["message"][:1000], "status": "failed", "run_id": run_id,
        })
        return result
    trace = [
        {"stage": "intent", "title": "理解任务", "detail": "已进入计划模式", "status": "completed"},
        {"stage": "inspect", "title": "读取本地元数据", "detail": f"数据库表 {len(local_context.get('database_tables', []))} 个；未读取原文", "status": "completed"},
        {"stage": "plan", "title": "生成执行计划", "detail": f"已生成 {len(plan.get('steps', []))} 个步骤；未执行检索、抽取或修改正式数据，仅保存计划审计", "status": "completed"},
    ]
    result = {
        "status": "plan", "plan": plan, "plan_text": plan_text, "instruction": instruction,
        "execution_route": route,
        "local_context": local_context,
        "message": "计划已生成。请检查或修改计划，确认后点击“执行此计划”。",
        "needs_review": False, "run_id": run_id,
        "route": {"task_type": "plan", "query": instruction}, "execution_trace": trace,
    }
    try:
        result["plan_id"] = save_execution_plan(run_id, instruction, route, plan, plan_text)
    except Exception as exc:
        failure = {
            "status": "failed",
            "message": f"计划已通过结构校验，但保存失败，未执行任何步骤：{exc}",
            "needs_review": True,
            "run_id": run_id,
            "execution_route": route,
        }
        finish_run(run_id, "failed", failure, str(exc))
        _emit_agent_event(progress_callback, {
            "stage": "plan_persistence", "title": "计划保存失败",
            "detail": failure["message"][:1000], "status": "failed", "run_id": run_id,
        })
        return failure
    finish_run(run_id, "completed", result)
    _emit_agent_event(progress_callback, {"stage": "completed", "title": "计划生成完成", "detail": f"已生成 {len(plan.get('steps', []))} 个步骤，等待人工确认", "status": "completed", "run_id": run_id})
    return result

def run_approved_plan(instruction: str, plan_text: str, route_plan: dict[str, Any], plan_run_id: str = "",
                      mode: str = "candidate",
                      provider_name: str = "openai", model: str | None = None,
                      base_url: str | None = None, protocol: str | None = None,
                      reasoning_effort: str | None = None,
                      plan_data: dict[str, Any] | None = None,
                      progress_callback=None,
                      pause_callback=None,
                      cancel_callback=None) -> dict[str, Any]:
    """Execute structured plan steps and resume from the first unfinished step."""
    if not str(instruction or "").strip():
        return {"status": "needs_review", "message": "计划缺少原始任务，无法执行。", "needs_review": True}
    stored_plan = get_execution_plan(plan_run_id=plan_run_id)
    plan_id = stored_plan.get("plan_id", "")
    if plan_id and str(stored_plan.get("status", "")) == "completed":
        raise ValueError("该计划已经完成；如需再次执行，请先生成新的计划")
    if plan_id and stored_plan.get("route_json"):
        try:
            stored_route = json.loads(stored_plan["route_json"])
        except (TypeError, ValueError, json.JSONDecodeError):
            stored_route = {}
        if stored_route and str(stored_route.get("task_type", "")) != str(route_plan.get("task_type", "")):
            raise ValueError("确认计划的执行路由与已保存计划不一致，请重新生成计划")
    try:
        if plan_data is not None and isinstance(plan_data, dict):
            structured_plan = json.loads(json.dumps(plan_data, ensure_ascii=False))
        elif stored_plan.get("plan_json"):
            structured_plan = json.loads(stored_plan.get("plan_json") or "{}")
        else:
            structured_plan = {}
        structured_plan = _parse_edited_plan_text(str(plan_text or ""), structured_plan)
        structured_plan = _normalise_plan_steps(structured_plan, route_plan)
        _validate_execution_plan(structured_plan)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        if plan_id:
            update_execution_plan(plan_id, status="failed", edited_text=str(plan_text or ""), error=str(exc))
        raise ValueError(f"确认计划无法解析：{exc}") from exc

    execution_run_id = create_run("approved_plan_execution", mode, provider_name, model, instruction)
    if plan_id:
        save_plan_steps(plan_id, structured_plan)
        update_execution_plan(
            plan_id, status="executing", edited_text=str(plan_text or ""),
            execution_run_id=execution_run_id, error="", plan=structured_plan,
        )
    steps = list_plan_steps(plan_id) if plan_id else []
    if not steps:
        steps = [{
            "step_id": "", "step_key": "__route__", "step_index": 1,
            "title": "执行已确认工作流", "detail": "", "action": route_plan.get("task_type", ""),
            "arguments": {}, "depends_on": [], "status": "pending", "requires_review": 0,
        }]
    elif any(step.get("step_key") != "__route__" for step in steps):
        # Ignore the synthetic checkpoint left by pre-action plan versions
        # once the plan has real structured steps.
        steps = [step for step in steps if step.get("step_key") != "__route__"]
    # Legacy rows may still contain the old __route__ checkpoint. Backfill its
    # action and use it as one explicit step instead of hiding the plan steps.
    if plan_id and any(step.get("step_key") == "__route__" for step in steps):
        for step in steps:
            if step.get("step_key") == "__route__" and not step.get("action"):
                step["action"] = str(route_plan.get("task_type") or "")
                update_plan_step(step.get("step_id", ""), input_value={"instruction": instruction, "route": route_plan})

    trace: list[dict[str, Any]] = [{
        "stage": "plan", "title": "人工确认计划",
        "detail": f"已确认 {len(steps)} 个结构化步骤，开始执行未完成步骤",
        "status": "completed",
    }]
    _emit_agent_event(progress_callback, {**trace[-1], "run_id": execution_run_id})
    step_results: list[dict[str, Any]] = []
    last_result: dict[str, Any] = {}
    current_step_id = ""
    completed_step_keys: set[str] = set()
    try:
        for step in steps:
            if callable(cancel_callback) and cancel_callback():
                raise PlanCancelled("用户已停止当前计划")
            if callable(pause_callback) and pause_callback():
                raise PlanPaused("用户已暂停当前计划")
            step_id = str(step.get("step_id") or "")
            current_step_id = step_id
            status = str(step.get("status") or "pending")
            if status in {"completed", "cancelled"}:
                completed_step_keys.add(str(step.get("step_key") or step.get("id") or ""))
                trace.append({
                    "stage": "plan_step", "title": str(step.get("title") or "步骤"),
                    "detail": "已完成，恢复时跳过", "status": "completed",
                })
                continue
            dependencies = step.get("depends_on") if isinstance(step.get("depends_on"), list) else []
            unmet = [str(item) for item in dependencies if str(item) and str(item) not in completed_step_keys]
            if unmet:
                raise ValueError(f"步骤 {step.get('title', '')} 的前置步骤未完成：{', '.join(unmet)}")
            if plan_id:
                check_plan_pause(plan_id)
            if step_id:
                update_plan_step(
                    step_id, status="running",
                    input_value={"instruction": instruction, "route": _plan_step_route(route_plan, step)},
                    run_id=execution_run_id,
                )
            trace.append({
                "stage": "plan_step", "title": str(step.get("title") or "步骤"),
                "detail": str(step.get("detail") or step.get("action") or "执行结构化步骤"),
                "status": "running",
            })
            _emit_agent_event(progress_callback, {**trace[-1], "run_id": execution_run_id})
            result = _execute_plan_step(
                step, str(instruction).strip(), str(plan_text or ""), route_plan,
                mode, provider_name, model, base_url, protocol, reasoning_effort,
                progress_callback=progress_callback,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
            last_result = result if isinstance(result, dict) else {"status": "completed", "output": result}
            step_results.append({
                "step_id": step_id, "step_key": step.get("step_key") or step.get("id", ""),
                "title": step.get("title", ""), "result": last_result,
            })
            if step_id:
                update_plan_step(step_id, status="completed", output_value=last_result, run_id=execution_run_id)
            completed_step_keys.add(str(step.get("step_key") or step.get("id") or ""))
            # The step is durably complete before the next safe-boundary check.
            # Do not let a pause/cancel request arriving at that boundary
            # rewrite the completed step's status.
            current_step_id = ""
            trace[-1].update({
                "detail": f"{step.get('title', '步骤')}：{last_result.get('message', last_result.get('status', '已完成'))}",
                "status": "completed",
            })
            _emit_agent_event(progress_callback, {**trace[-1], "run_id": execution_run_id})
            if plan_id:
                check_plan_pause(plan_id)
    except PlanCancelled as exc:
        if current_step_id:
            update_plan_step(current_step_id, status="cancelled", error=str(exc), run_id=execution_run_id)
        if plan_id:
            update_execution_plan(plan_id, status="cancelled", error=str(exc), execution_run_id=execution_run_id)
        cancelled_result = {
            "status": "cancelled", "message": "计划已在安全检查点取消，已完成步骤和证据仍保留。",
            "needs_review": True, "plan_id": plan_id,
            "plan_run_id": str(plan_run_id or ""), "run_id": execution_run_id,
            "step_results": step_results,
            "execution_trace": trace + [{"stage": "plan", "title": "计划取消", "detail": str(exc), "status": "needs_review"}],
        }
        finish_run(execution_run_id, "cancelled", cancelled_result, str(exc))
        return cancelled_result
    except PlanPaused as exc:
        if current_step_id:
            update_plan_step(current_step_id, status="paused", error=str(exc), run_id=execution_run_id)
        if plan_id:
            update_execution_plan(plan_id, status="paused", error=str(exc), execution_run_id=execution_run_id)
        paused_result = {
            "status": "paused", "message": "计划已在步骤边界暂停，可以恢复后继续。",
            "needs_review": True, "plan_id": plan_id,
            "plan_run_id": str(plan_run_id or ""), "run_id": execution_run_id,
            "step_results": step_results,
            "execution_trace": trace + [{"stage": "plan", "title": "计划暂停", "detail": str(exc), "status": "needs_review"}],
        }
        finish_run(execution_run_id, "paused", paused_result, str(exc))
        return paused_result
    except Exception as exc:
        if current_step_id:
            update_plan_step(current_step_id, status="failed", error=str(exc), run_id=execution_run_id)
        if plan_id:
            update_execution_plan(plan_id, status="failed", error=str(exc), execution_run_id=execution_run_id)
        finish_run(execution_run_id, "failed", error=str(exc))
        raise

    result = dict(last_result or {
        "status": "completed", "message": "计划步骤已完成。", "needs_review": True,
    })
    result["status"] = result.get("status") if result.get("status") in {"answered", "candidate", "needs_review", "completed"} else "completed"
    result["message"] = result.get("message") or "计划步骤已完成。"
    result["approved_plan"] = str(plan_text or "").strip()
    result["plan_run_id"] = str(plan_run_id or "")
    result["plan_id"] = plan_id
    result["run_id"] = execution_run_id
    result["step_results"] = step_results
    result["execution_trace"] = trace + [
        {"stage": "plan", "title": "计划完成", "detail": f"已处理 {len(step_results)} 个未完成步骤；正式数据仍遵循审核和发布规则", "status": "completed"},
    ]
    _emit_agent_event(progress_callback, {**result["execution_trace"][-1], "run_id": execution_run_id})
    finish_run(execution_run_id, "completed", result)
    if plan_id:
        update_execution_plan(
            plan_id, status="completed", edited_text=str(plan_text or ""),
            execution_run_id=execution_run_id, plan=structured_plan,
        )
    return result

def _peptide_ai_candidates(local_result: dict[str, Any], evidence: list[dict[str, Any]] | None = None,
                           max_quote_chars: int = 1400) -> list[dict[str, Any]]:
    """Build a small sequence-to-evidence index for the semantic model pass.

    The local pass is only a locator. It gives the model the exact sequence,
    stable entity ID, direct occurrences, and ranked paper-wide origin excerpts
    instead of the whole paper or the hundreds of derived field proposals.
    """
    grouped: dict[str, dict[str, Any]] = {}
    evidence_by_id = {
        str(item.get("evidence_id") or "").strip(): item
        for item in (evidence or [])
        if isinstance(item, dict) and str(item.get("evidence_id") or "").strip()
    }
    for proposal in local_result.get("proposals", []) if isinstance(local_result, dict) else []:
        if not isinstance(proposal, dict):
            continue
        field = str(proposal.get("field_name") or "").strip()
        value = proposal.get("proposed_value")
        entity_id = str(proposal.get("entity_id") or "").strip()
        if not entity_id:
            continue
        item = grouped.setdefault(entity_id, {
            "entity_id": entity_id, "sequence": "", "evidence_ids": [],
            "locator": "", "quote": "", "context": [],
        })
        if field in {"peptide", "peptide_sequence"} and str(value or "").strip():
            item["sequence"] = str(value).strip()
        if field in {"original_origin_text", "research_use", "study_purpose", "experiment", "assay"}:
            text_value = str(value or "").strip()
            if text_value and text_value not in item["context"]:
                item["context"].append(text_value)
        for evidence_id in proposal.get("evidence_ids", []) if isinstance(proposal.get("evidence_ids"), list) else []:
            key = str(evidence_id or "").strip()
            if key and key not in item["evidence_ids"]:
                item["evidence_ids"].append(key)
        if not item["locator"]:
            item["locator"] = str(proposal.get("locator") or "").strip()
        quote = str(proposal.get("quote") or "").strip()
        if quote and len(quote) > len(item["quote"]):
            item["quote"] = quote
    candidates = []
    for item in grouped.values():
        sequence = str(item.get("sequence") or "").strip()
        if not sequence or not item.get("evidence_ids"):
            continue
        context = " ".join(item.get("context") or [])
        quote = str(item.get("quote") or "").strip()
        if context:
            quote = (quote + " " + context).strip()
        sequence = str(item.get("sequence") or "").strip().upper()
        known_ids = [str(value).strip() for value in item.get("evidence_ids", []) if str(value).strip()]
        ranked_evidence: list[tuple[int, int, dict[str, Any]]] = []
        for evidence_index, source_item in enumerate(evidence_by_id.values()):
            source_quote = str(source_item.get("quote") or "")
            if not source_quote.strip():
                continue
            source_locator = str(source_item.get("locator") or "").lower()
            direct = bool(sequence and sequence in source_quote.upper())
            marker_count = len(_PEPTIDE_ORIGIN_MARKERS.findall(source_quote))
            section_score = sum(2 for term in ("abstract", "results", "methods", "discussion", "table", "figure", "supplement") if term in source_locator)
            score = (100 if direct else 0) + marker_count * 12 + section_score
            if str(source_item.get("evidence_id") or "") in known_ids:
                score += 30
            ranked_evidence.append((score, -evidence_index, source_item))
        ranked_evidence.sort(key=lambda row: (row[0], row[1]), reverse=True)
        evidence_bundle: list[dict[str, str]] = []
        bundle_ids: list[str] = []
        for score, _index, source_item in ranked_evidence:
            if score <= 0 and evidence_bundle:
                break
            source_id = str(source_item.get("evidence_id") or "").strip()
            if not source_id or source_id in bundle_ids:
                continue
            excerpt = _peptide_evidence_excerpt(source_item, sequence, max_quote_chars)
            if not excerpt:
                continue
            evidence_bundle.append({
                "evidence_id": source_id,
                "locator": str(source_item.get("locator") or ""),
                "quote": excerpt,
            })
            bundle_ids.append(source_id)
            # One direct occurrence plus a few distant origin excerpts is
            # enough for a bounded request and keeps evidence IDs auditable.
            if len(evidence_bundle) >= 5:
                break
        if not evidence_bundle and quote:
            evidence_bundle = [{
                "evidence_id": known_ids[0] if known_ids else "",
                "locator": str(item.get("locator") or ""),
                "quote": re.sub(r"\s+", " ", quote)[:max_quote_chars],
            }]
            bundle_ids = [value for value in [evidence_bundle[0]["evidence_id"]] if value]
        item["evidence_ids"] = bundle_ids or known_ids
        item["evidence_bundle"] = evidence_bundle
        item["quote"] = re.sub(r"\s+", " ", quote)[:max_quote_chars]
        # The request only needs the compact combined excerpt. Keeping the
        # intermediate context list would silently duplicate the same text in
        # every JSON payload and recreate the oversized-request problem.
        item.pop("context", None)
        candidates.append(item)
    return candidates

def _peptide_ai_groups(candidates: list[dict[str, Any]], max_items: int = 8,
                       max_chars: int = 7200) -> list[list[dict[str, Any]]]:
    """Pack a paper's candidate peptides into bounded, independent requests."""
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_chars = 0
    for candidate in candidates:
        item_chars = len(json.dumps(candidate, ensure_ascii=False, default=str))
        if current and (len(current) >= max_items or current_chars + item_chars > max_chars):
            groups.append(current)
            current = []
            current_chars = 0
        current.append(candidate)
        current_chars += item_chars
    if current:
        groups.append(current)
    return groups

def _document_agent_tool_schemas() -> list[dict[str, Any]]:
    """Return only the read-only paper tools for a document Agent session."""
    from agent_tools import build_default_registry
    allowed = {"open_document", "read_document", "search_document"}
    return [schema for schema in build_default_registry().schemas()
            if str(schema.get("name") or "") in allowed]

def execute_agent_tool(name: str, arguments: dict[str, Any], agent_run_id: str = "") -> dict[str, Any]:
    """Execute one allow-listed tool and return an auditable result envelope."""
    from agent_tools import build_default_registry
    return build_default_registry().execute(name, arguments, agent_run_id)

def enqueue_task(task_type: str, context: dict[str, Any], mode: str, provider: str,
                 model: str | None, *, status: str = "queued",
                 conversation_id: str = "", skill_id: str = "",
                 parent_run_id: str = "", requires_approval: bool = False) -> str:
    if status not in {"queued", "awaiting_approval", "paused", "cancelled"}:
        raise ValueError("任务初始状态不受支持")
    task_id = stable_id("task", f"{task_type}|{json.dumps(context, sort_keys=True, ensure_ascii=False)}|{time.time_ns()}")
    conn = connect()
    conn.execute(
        "INSERT INTO agent_tasks(task_id,task_type,mode,provider,model,input_json,status,run_id,error,created_at,updated_at,conversation_id,skill_id,parent_run_id,requires_approval,attempt_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (task_id, task_type, mode, provider, model, json.dumps(context, ensure_ascii=False),
         status, "", "", utc_now(), utc_now(), conversation_id, skill_id, parent_run_id,
         int(bool(requires_approval)), 0),
    )
    conn.commit()
    conn.close()
    return task_id

def list_tasks(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM agent_tasks "
        "ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 "
        "WHEN 'awaiting_approval' THEN 2 WHEN 'paused' THEN 3 ELSE 4 END, "
        "updated_at DESC, created_at DESC LIMIT ?",
        (max(1, min(int(limit or 100), 1000)),),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def set_task_status(task_id: str, status: str) -> None:
    if status not in {"queued", "awaiting_approval", "paused", "cancelled"}:
        raise ValueError("Task status must be queued、awaiting_approval、paused 或 cancelled")
    conn = connect()
    conn.execute("UPDATE agent_tasks SET status=?, updated_at=? WHERE task_id=?", (status, utc_now(), task_id))
    conn.commit()
    conn.close()

def approve_agent_task(task_id: str) -> dict[str, Any]:
    """Move an extraction task from the approval gate to the runnable queue."""
    key = str(task_id or "").strip()
    if not key:
        raise ValueError("任务编号不能为空")
    conn = connect()
    cursor = conn.execute(
        "UPDATE agent_tasks SET status='queued',requires_approval=0,updated_at=? WHERE task_id=? AND status='awaiting_approval'",
        (utc_now(), key),
    )
    row = conn.execute("SELECT * FROM agent_tasks WHERE task_id=?", (key,)).fetchone()
    conn.commit()
    conn.close()
    if cursor.rowcount != 1:
        raise ValueError("任务不存在，或当前状态不需要确认")
    return dict(row) if row else {"task_id": key, "status": "queued"}

def _filter_extractable_candidate_ids(candidate_ids: list[str] | None,
                                     *, allow_abstract: bool = False) -> tuple[list[str], int]:
    """Keep queued extraction jobs bounded to locally available sources.

    Pipeline tasks created by older builds may contain every metadata hit in a
    search (including paywalled and blocked papers).  Re-check the database at
    execution time so a resumed task cannot spend a run retrying records that
    have no local full text.  The second return value is the number removed.
    """
    requested = [str(item).strip() for item in (candidate_ids or []) if str(item).strip()]
    if not requested:
        return [], 0
    conn = connect()
    rows = []
    # Keep well below SQLite's variable limit for databases built with the
    # older 999-parameter default.
    for start in range(0, len(requested), 500):
        chunk = requested[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(conn.execute(
            f"SELECT candidate_id,download_status,fulltext_status FROM literature_candidates "
            f"WHERE candidate_id IN ({placeholders})",
            tuple(chunk),
        ).fetchall())
    conn.close()
    available: list[str] = []
    seen: set[str] = set()
    for row in rows:
        key = str(row["candidate_id"] or "").strip()
        download_status = str(row["download_status"] or "").strip().lower()
        fulltext_status = str(row["fulltext_status"] or "").strip().lower()
        if not key or key in seen or download_status not in {"downloaded", "cached"}:
            continue
        if not allow_abstract and fulltext_status == "abstract_downloaded":
            continue
        seen.add(key)
        available.append(key)
    return available, max(0, len(requested) - len(available))

def export_audit_report(path: str) -> None:
    conn = connect()
    output = Path(path)
    output.mkdir(parents=True, exist_ok=True)
    tables = {
        "agent_runs": "SELECT * FROM agent_runs ORDER BY started_at DESC",
        "agent_runtime_events": "SELECT * FROM agent_runtime_events ORDER BY created_at DESC, sequence_no",
        "agent_plans": "SELECT * FROM agent_plans ORDER BY updated_at DESC",
        "agent_plan_steps": "SELECT * FROM agent_plan_steps ORDER BY updated_at DESC, step_index",
        "proposals": "SELECT * FROM field_proposals ORDER BY created_at DESC",
        "evidence": "SELECT * FROM evidence_items ORDER BY retrieved_at DESC",
        "literature_candidates": "SELECT * FROM literature_candidates ORDER BY last_seen_at DESC",
        "literature_download_attempts": "SELECT * FROM literature_download_attempts ORDER BY started_at DESC",
        "literature_field_status": "SELECT * FROM literature_field_status ORDER BY updated_at DESC",
        "literature_search_hits": "SELECT * FROM literature_search_hits ORDER BY seen_at DESC",
        "literature_labels": "SELECT * FROM literature_labels ORDER BY created_at DESC",
        "audit": "SELECT * FROM audit_log ORDER BY created_at DESC",
    }
    try:
        for name, query in tables.items():
            rows = conn.execute(query).fetchall()
            with (output / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(rows[0].keys() if rows else [])
                writer.writerows(tuple(row) for row in rows)
        (output / "report_metadata.json").write_text(
            json.dumps({"generated_at": utc_now(), "format": "csv"}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    finally:
        conn.close()

def export_database_release(path: str, version_label: str = "") -> dict[str, Any]:
    """Export an immutable release containing formal data only.

    The working database intentionally contains candidate observations, failed
    tasks, model proposals and review queues.  Copying it verbatim would make
    a release look like a formal database while still exposing unreviewed
    records.  The release keeps the same schema for compatibility, then
    removes working-state rows before writing the release tables and manifest.
    """
    output = Path(path).expanduser().resolve()
    safe_label = "".join(
        character if (character.isalnum() or character in "-_.") else "_"
        for character in (version_label.strip() or datetime.now().strftime("v%Y%m%d_%H%M%S"))
    ).strip("._") or datetime.now().strftime("v%Y%m%d_%H%M%S")
    release_dir = output / f"tcr_pmhc_release_{safe_label}"
    if release_dir.exists() and any(release_dir.iterdir()):
        raise FileExistsError(f"发布版本目录已存在：{release_dir}")
    release_dir.mkdir(parents=True, exist_ok=True)

    conn = connect()
    try:
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(FULL)")
        conn.commit()
        conn.close()
        conn = None
        sqlite_path = release_dir / "tcr_pmhc_curation.sqlite"
        shutil.copy2(DB, sqlite_path)
        conn = sqlite3.connect(str(sqlite_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=OFF")

        # Keep the schema, but clear all working queues and unreviewed data.
        # Formal observations, evidence and definitions remain available for
        # downstream analysis without exposing candidate/model state.
        for table in (
            "candidate_observations", "literature_processing_state",
            "literature_field_status", "literature_labels", "literature_candidates",
            "literature_download_attempts",
            "literature_search_hits", "literature_search_progress", "literature_searches",
            "imported_records", "import_batches",
            "agent_runtime_events", "agent_plan_steps", "agent_plans", "agent_tasks",
            "agent_messages", "agent_conversations", "agent_runs",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM field_proposals WHERE status <> 'published'")
        conn.execute("DELETE FROM score_components WHERE review_status <> 'published'")
        conn.execute(
            "DELETE FROM label_assignments WHERE review_status NOT IN ('confirmed','confirmed_metadata')"
        )
        # Labels are exported only when they can be resolved to a formal
        # observation.  This prevents paper-only suggestions from leaking into
        # the peptide database release.
        conn.execute(
            "DELETE FROM label_assignments WHERE "
            "(subject_type='formal_observation' AND NOT EXISTS "
            " (SELECT 1 FROM observations o WHERE o.observation_id=label_assignments.subject_id)) "
            "OR (subject_type IN ('peptide_observation','literature_candidate') AND NOT EXISTS "
            " (SELECT 1 FROM observations o WHERE "
            " o.observation_id=label_assignments.subject_id "
            " OR o.payload_json LIKE '%' || char(34) || 'entity_id' || char(34) || ': ' || char(34) || label_assignments.subject_id || char(34) || '%' "
            " OR o.payload_json LIKE '%' || char(34) || 'candidate_id' || char(34) || ': ' || char(34) || label_assignments.subject_id || char(34) || '%'))"
        )
        # Candidate/proposal audit entries are not part of a formal release.
        # Keep audits for formal observations, published scores and labels.
        conn.execute(
            "DELETE FROM audit_log WHERE entity_type IN "
            "('candidate_observation','literature_candidate','agent_task')"
        )
        conn.execute(
            "DELETE FROM audit_log WHERE entity_type='proposal' AND NOT EXISTS "
            "(SELECT 1 FROM field_proposals p WHERE p.entity_id=audit_log.entity_id AND p.status='published')"
        )
        conn.commit()

        tables = {
            "observations": "SELECT * FROM observations ORDER BY published_at DESC",
            "score_components": "SELECT * FROM score_components WHERE review_status='published' ORDER BY updated_at DESC",
            "label_definitions": "SELECT * FROM label_definitions ORDER BY group_key,label_name",
            "label_assignments": "SELECT * FROM label_assignments WHERE review_status IN ('confirmed','confirmed_metadata') ORDER BY updated_at DESC",
            "studies": "SELECT * FROM studies ORDER BY journal, year DESC, pmid",
            "evidence_items": "SELECT * FROM evidence_items ORDER BY retrieved_at DESC",
            "field_proposals": "SELECT * FROM field_proposals WHERE status='published' ORDER BY created_at DESC",
            "review_actions": "SELECT * FROM review_actions ORDER BY updated_at DESC",
            "audit_log": "SELECT * FROM audit_log ORDER BY created_at DESC",
        }
        counts: dict[str, int] = {}
        for name, query in tables.items():
            rows = conn.execute(query).fetchall()
            counts[name] = len(rows)
            with (release_dir / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(rows[0].keys() if rows else [])
                writer.writerows(tuple(row) for row in rows)

        manifest = {
            "release_label": safe_label,
            "generated_at": utc_now(),
            "sqlite_file": sqlite_path.name,
            "sqlite_sha256": hashlib.sha256(sqlite_path.read_bytes()).hexdigest(),
            "formal_record_count": counts["observations"],
            "table_counts": counts,
            "source_database": "local versioned SQLite",
            "candidate_records_excluded": True,
            "unreviewed_proposals_excluded": True,
            "unconfirmed_labels_excluded": True,
        }
        (release_dir / "release_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"release_dir": str(release_dir), **manifest}
    finally:
        if conn is not None:
            conn.close()
