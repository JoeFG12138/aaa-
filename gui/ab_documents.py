"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_documents. Import through gui.agent_backend for stability.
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
    from .ab_core import ACTIVE_RECORD_STATUS, DATA, LITERATURE_LABELS, MASTER_INDEX_COLUMNS, PLAN_ACTIONS, PLAN_STEP_STATUSES, REVIEW_ACTIONS, _ACTIVE_DOCUMENT_RUNS, _ACTIVE_DOCUMENT_RUNS_LOCK, _DOCUMENT_AGENT_SESSIONS, _DOCUMENT_AGENT_SESSIONS_LOCK, _LITERATURE_PROGRESS_DEFAULTS, _is_plausible_peptide_value, _log_swallowed, _normalise_peptide_classification, _register_peptide_observation_entity, canonical_peptide_classification, connect, stable_id, utc_now
else:  # pragma: no cover - top-level module import
    from ab_core import ACTIVE_RECORD_STATUS, DATA, LITERATURE_LABELS, MASTER_INDEX_COLUMNS, PLAN_ACTIONS, PLAN_STEP_STATUSES, REVIEW_ACTIONS, _ACTIVE_DOCUMENT_RUNS, _ACTIVE_DOCUMENT_RUNS_LOCK, _DOCUMENT_AGENT_SESSIONS, _DOCUMENT_AGENT_SESSIONS_LOCK, _LITERATURE_PROGRESS_DEFAULTS, _is_plausible_peptide_value, _log_swallowed, _normalise_peptide_classification, _register_peptide_observation_entity, canonical_peptide_classification, connect, stable_id, utc_now

if __package__:
    from .ab_literature import PlanCancelled, PlanPaused, _active_label_catalog, _attach_peptide_origin_classifier, _emit_agent_event, _ensure_master_record_index, _europepmc_download_urls, _fill_missing_label_entities, _fill_missing_proposal_entities, _find_valid_literature_cache, _is_model_timeout_error, _jats_structural_units, _literature_item_candidate_id, _local_peptide_extraction, _new_label_evidence_context, _normalise_antigen_class, _normalise_antigen_evidence_tags, _openalex_abstract, _parse_execution_plan, _pdf_structural_units, _read_plan_context, _review_route_from_text, _stage_entity_evidence, _validate_execution_plan, _year_from_date, create_run, deduplicate_peptide_candidates, download_literature_candidate, extract_requested_paper_count, finish_run, is_literature_search_request, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent, save_agent_label_suggestions, save_agent_new_label_proposals, save_agent_proposals, save_agent_score_suggestions, save_plan_steps, search_candidate_observations_page, search_imported_records, search_literature_candidates_page, search_literature_observation_page, search_observations, search_pubmed, search_records, update_execution_plan
else:  # pragma: no cover - top-level module import
    from ab_literature import PlanCancelled, PlanPaused, _active_label_catalog, _attach_peptide_origin_classifier, _emit_agent_event, _ensure_master_record_index, _europepmc_download_urls, _fill_missing_label_entities, _fill_missing_proposal_entities, _find_valid_literature_cache, _is_model_timeout_error, _jats_structural_units, _literature_item_candidate_id, _local_peptide_extraction, _new_label_evidence_context, _normalise_antigen_class, _normalise_antigen_evidence_tags, _openalex_abstract, _parse_execution_plan, _pdf_structural_units, _read_plan_context, _review_route_from_text, _stage_entity_evidence, _validate_execution_plan, _year_from_date, create_run, deduplicate_peptide_candidates, download_literature_candidate, extract_requested_paper_count, finish_run, is_literature_search_request, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent, save_agent_label_suggestions, save_agent_new_label_proposals, save_agent_proposals, save_agent_score_suggestions, save_plan_steps, search_candidate_observations_page, search_imported_records, search_literature_candidates_page, search_literature_observation_page, search_observations, search_pubmed, search_records, update_execution_plan

if __package__:
    from .ab_modelio import DownloadCancelled, ModelRequestPaused, OpenAIProvider, _candidate_payload_field, _classification_fields, _is_protected_fulltext_url, _merge_model_evidence_ids, _merge_model_text, _mutation_evidence_fields, _normalise_agent_output, _normalise_extraction_status, _tags_match, fetch_article_fulltext, literature_data_profile, pubmed_abstract_url, save_evidence, save_label_assignment
else:  # pragma: no cover - top-level module import
    from ab_modelio import DownloadCancelled, ModelRequestPaused, OpenAIProvider, _candidate_payload_field, _classification_fields, _is_protected_fulltext_url, _merge_model_evidence_ids, _merge_model_text, _mutation_evidence_fields, _normalise_agent_output, _normalise_extraction_status, _tags_match, fetch_article_fulltext, literature_data_profile, pubmed_abstract_url, save_evidence, save_label_assignment

def infer_local_route(instruction: str, session_context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Recognize common beginner requests without spending a router request.

    The model remains available for ambiguous or domain-specific language, but
    these deterministic routes make the desktop usable when a gateway is
    unavailable and prevent short requests such as ``查询本地数据`` from being
    sent back as repetitive clarification prompts.
    """
    raw = str(instruction or "").strip()
    value = re.sub(r"\s+", "", raw.lower())
    if not value:
        return None

    # “查看执行计划” is a read operation. It must be resolved before the
    # mutation-oriented parser sees the substring “执行计划”.
    if any(marker in value for marker in ("查看执行计划", "列出计划", "计划列表", "listplans")):
        return {
            "query": raw, "pair_key": "", "document_path": "", "pmid": "",
            "antigen_class": "", "antigen_evidence_tags": [], "needs_review": False,
            "task_type": "list_plans", "rationale": "识别为本地只读计划查询",
        }

    review_plan = _review_route_from_text(raw, session_context)
    if review_plan is not None:
        return review_plan

    # Read-only catalogues are deterministic and do not require a model key.
    # Keep these phrases explicit so ordinary “筛选文献” requests still use
    # the literature route below.
    catalogue_base = {
        "query": raw, "pair_key": "", "document_path": "", "pmid": "",
        "antigen_class": "", "antigen_evidence_tags": [], "needs_review": False,
    }
    catalogue_routes = (
        (("列出标签", "查看标签定义", "标签目录", "有哪些标签", "listlabels"), "list_labels"),
        (("查看标签赋值", "列出标签赋值", "标签赋值", "listlabelassignments"), "list_label_assignments"),
        (("查看证据", "列出证据", "原文证据", "evidenceitems", "listevidence"), "list_evidence"),
        (("查看研究", "列出论文", "研究目录", "liststudies"), "list_studies"),
        (("查看任务", "列出任务", "任务队列", "listtasks"), "list_tasks"),
        (("查看候选观察", "列出候选观察", "待确认观察", "listcandidates"), "list_candidates"),
        (("查看字段提案", "列出字段提案", "待审核字段", "listproposals"), "list_proposals"),
        (("查看评分候选", "列出评分", "评分队列", "listscores"), "list_scores"),
        (("查看导入批次", "列出导入批次", "导入批次", "listimportbatches"), "list_import_batches"),
        (("查看导入记录", "列出导入记录", "导入行", "listimportrecords"), "list_import_records"),
        (("查看执行计划", "列出计划", "计划列表", "listplans"), "list_plans"),
    )
    for markers, task_key in catalogue_routes:
        if any(marker in value for marker in markers):
            return {**catalogue_base, "task_type": task_key, "rationale": "识别为本地只读目录查询"}

    prior_search_id = str((session_context or {}).get("search_id") or "").strip()
    last_task_type = str((session_context or {}).get("last_task_type") or "").strip()
    last_query = str((session_context or {}).get("last_query") or "").strip()
    is_retry_request = value in {
        "重试", "重试当前任务", "恢复", "恢复任务", "再次执行", "retry", "resume",
    }
    is_continue_request = value in {
        "继续", "继续处理", "继续检索", "再找一些", "再找文献", "再检索", "再搜索",
        "继续找", "继续搜索", "下一批", "下一页", "更多", "更多文献",
        "next", "continue", "more", "nextpage", "nextbatch",
    } or (
        ("继续" in value or "下一批" in value or "下一页" in value)
        and any(token in value for token in ("检索", "搜索", "找", "处理", "查询", "search", "next"))
    )
    if prior_search_id and any(marker in value for marker in ("开放全文", "可获取全文", "openaccess", "open access", "只看全文", "只看摘要", "筛选期刊", "过滤期刊", "筛选", "过滤")):
        return {
            "task_type": "filter_literature", "query": raw, "search_id": prior_search_id,
            "pair_key": "", "document_path": "", "pmid": "", "antigen_class": "",
            "antigen_evidence_tags": [], "rationale": "沿用上一轮文献检索结果进行筛选", "needs_review": False,
        }

    if prior_search_id and any(marker in value for marker in (
        "加入待确认", "加入待审核", "放入待确认", "放入待审核", "queue", "待确认组",
    )):
        return {
            "task_type": "queue_literature", "query": raw, "search_id": prior_search_id,
            "pair_key": "", "document_path": "", "pmid": "", "antigen_class": "",
            "antigen_evidence_tags": [], "rationale": "沿用上一轮筛选结果加入论文待确认组", "needs_review": True,
        }

    if prior_search_id and any(marker in value for marker in (
        "抽取这些", "提取这些", "抽取论文", "提取论文", "抽取文献", "提取文献",
        "抽取全文", "提取全文", "extract selected", "extract papers",
    )):
        return {
            "task_type": "extract_literature", "query": raw, "search_id": prior_search_id,
            "pair_key": "", "document_path": "", "pmid": "", "antigen_class": "",
            "antigen_evidence_tags": [], "rationale": "仅处理已加入待确认组的论文", "needs_review": True,
        }

    # Short follow-ups should continue the last explicit workflow instead of
    # being sent back to the router as an unrelated, target-free request.
    # Retry/resume is intentionally included here; it is the one case where
    # reusing the previous task is explicit rather than accidental.
    if is_continue_request or is_retry_request:
        if last_task_type in {"search_all", "search_literature", "literature_pipeline", "filter_literature", "queue_literature", "extract_literature", "extract_candidate_fields"} and last_query:
            return {
                "task_type": last_task_type if is_retry_request else "search_all",
                "query": last_query, "search_id": prior_search_id,
                "document_path": last_query if last_task_type == "extract_candidate_fields" else "",
                "continue_search": is_continue_request and not is_retry_request,
                "retry": is_retry_request,
                "pair_key": "", "document_path": "", "pmid": "", "antigen_class": "",
                "antigen_evidence_tags": [], "rationale": "继续上一轮文献检索", "needs_review": False,
            }
        if last_task_type in {"search_local", "find_tumor_antigens"} and last_query:
            return {
                "task_type": "search_local", "query": last_query, "search_id": "",
                "continue_search": True,
                "pair_key": "", "document_path": "", "pmid": "", "antigen_class": "",
                "antigen_evidence_tags": [], "rationale": "继续上一轮本地数据查询", "needs_review": False,
            }

    # Questions about a workflow are answers, not an instruction to run it.
    # Chinese markers are matched as substrings; English markers must be whole
    # words on the ORIGINAL text (value removes all spaces), otherwise "can"
    # in "cancer"/"candidate" or "how" in "show" would be misread as a
    # question and route a concrete request to general_question.
    zh_explanation_markers = ("如何", "怎么", "为什么", "是什么", "什么是", "何谓")
    zh_permission_markers = ("能否", "可以吗", "是否")
    raw_lower = raw.lower()
    asks_explanation = any(marker in value for marker in zh_explanation_markers) or bool(
        re.search(r"\b(?:what|how|why)\b", raw_lower, re.IGNORECASE)
    )
    asks_permission = any(marker in value for marker in zh_permission_markers) or bool(
        re.search(r"\bcan\b", raw_lower, re.IGNORECASE)
    )
    action_intent_markers = (
        "帮我", "请帮", "检索", "搜索", "查找", "查询", "找文献", "找论文", "执行", "开始",
        "extract", "search", "find", "run",
    )
    explicit_execution_markers = (
        "立即执行", "开始执行", "执行任务", "开始检索", "开始搜索", "直接检索",
        "run now", "search now", "execute",
    )
    if asks_permission:
        # "能否帮我检索" is an actionable request; a bare "能否回答" is
        # an ordinary question and should be answered by the model.
        asks_explanation = not any(marker in value for marker in action_intent_markers)
    # Interrogative wording has priority over the presence of polite words
    # such as "请" or "帮我". "请问如何检索" is asking for an explanation;
    # "请检索" is an imperative and has no interrogative marker.
    if asks_explanation and not any(marker in value for marker in explicit_execution_markers):
        return {
            "task_type": "general_question", "query": raw, "pair_key": "",
            "document_path": "", "pmid": "", "antigen_class": "",
            "antigen_evidence_tags": [], "rationale": "识别为普通说明问题", "needs_review": False,
        }

    base = {
        "query": raw, "pair_key": "", "document_path": "", "pmid": "",
        "antigen_class": "", "antigen_evidence_tags": [], "needs_review": False,
    }
    if is_literature_search_request(raw):
        compact = re.sub(r"\s+", "", value)
        search_only = any(marker in compact for marker in ("只检索", "仅检索", "只搜索", "只找论文", "只找文献", "仅查论文", "仅查文献", "searchonly"))
        route = {
            **base,
            "task_type": "search_all" if search_only else "literature_pipeline",
            "rationale": "识别为仅检索请求" if search_only else "识别为论文检索、下载、标签和抽取任务准备请求",
        }
        # An explicit count is a hard constraint, not decoration.  Carry it
        # forward as a slot so downstream code cannot replace it with the
        # pipeline's broad 1000-record default.
        requested_count = extract_requested_paper_count(raw)
        if requested_count:
            route["max_records"] = requested_count
            # An explicit count means the user wants to inspect that small
            # set first.  Show the papers instead of silently running model
            # extraction over them; "抽取这些" continues the same search.
            route["create_extraction_task"] = False
            route["rationale"] += f"；用户限定 {requested_count} 篇，先展示结果，抽取需另行确认"
        return route

    pmid_match = re.search(r"(?:pmid\s*[:：]?\s*|pubmed\s+)(\d{5,})", raw, re.IGNORECASE)
    doi_match = re.search(r"10\.\d{4,9}/\S+", raw, re.IGNORECASE)
    path_match = re.search(r"(?:[A-Za-z]:[\\/])?[^\n ]+\.(?:pdf|txt)\b", raw, re.IGNORECASE)
    if any(marker in value for marker in ("抽取", "提取", "读取全文", "extract", "全文证据")) and (pmid_match or doi_match or path_match):
        document_path = path_match.group(0) if path_match else (f"PMID:{pmid_match.group(1)}" if pmid_match else f"DOI:{doi_match.group(0)}")
        return {**base, "task_type": "extract_candidate_fields", "document_path": document_path,
                "pmid": pmid_match.group(1) if pmid_match else "", "rationale": "识别为论文证据抽取请求"}

    if any(marker in value for marker in ("冲突", "重叠", "交叉", "比较来源", "compare", "conflict", "overlap")):
        pair_match = re.search(r"pair[_ -]?([A-Za-z0-9_-]{6,})", raw, re.IGNORECASE)
        return {**base, "task_type": "compare_observations", "pair_key": pair_match.group(0) if pair_match else "",
                "rationale": "识别为跨来源观察组比较请求"}

    if any(marker in value for marker in ("真实性评分", "可信度评分", "六维评分", "score", "评分")):
        return {**base, "task_type": "propose_score_components", "rationale": "识别为真实性评分建议请求"}

    local_markers = ("本地", "数据库", "数据", "记录", "观察组", "pair", "cdr3", "pmhc", "tcr", "hla", "mhc", "local", "record")
    lookup_markers = ("查询", "查看", "浏览", "筛选", "找", "搜索", "检索", "列出", "显示", "lookup", "browse", "query")
    if any(marker in value for marker in local_markers) and any(marker in value for marker in lookup_markers):
        return {**base, "task_type": "search_local", "rationale": "识别为本地 TCR-pMHC 数据查询请求"}

    if any(marker in value for marker in ("你好", "您好", "谢谢", "你是谁", "什么模型", "帮助", "能做什么", "hello", "hi")):
        return {**base, "task_type": "general_question", "rationale": "识别为普通问答或帮助请求"}
    return None

def _header_token(value: str) -> str:
    return "".join(character for character in str(value or "").strip().lower() if character.isalnum())

def _normalise_sequence(value: Any) -> str:
    return "".join(str(value or "").upper().split())

def evidence_backed_peptide_origin_classification(value: Any, evidence_text: Any = "",
                                                  agent_context: Any = "") -> str:
    """Resolve a label only when the saved evidence contains a decisive origin marker.

    This is a safety normalization layer for Agent proposals.  It does not
    invent a class from a generic ``neoantigen`` or ``non-canonical`` phrase;
    it only corrects two recurring ambiguities where nearby wording is known
    to be misleading: codon reassignment/substitutants are non-genetic protein
    modifications, and explicit dORF/lncRNA/TE origins are noncoding-derived.
    """
    label = canonical_peptide_classification(value)
    if not label:
        return ""
    text = " ".join(str(item or "") for item in (evidence_text, agent_context)).lower()
    if not text.strip():
        return label
    # A wild-type peptide explicitly used as the comparator for a named
    # protein is a canonical coding-region peptide.  Older extraction runs
    # often left these controls as ``unclassified`` because they did not emit
    # the literal phrase "canonical protein".  Require the peptide wording
    # and reject competing origin markers so this recovery remains evidence
    # backed and does not relabel fusion, ORF, mutation, or PTM peptides.
    wild_type_peptide = bool(re.search(
        r"(?:\bwt\b|[a-z0-9]+wt\b|wild[- ]?type|野生型).{0,100}(?:peptide|nonamer|decamer|肽)"
        r"|(?:peptide|nonamer|decamer|肽).{0,100}(?:\bwt\b|[a-z0-9]+wt\b|wild[- ]?type|野生型)",
        text, re.IGNORECASE | re.DOTALL,
    ))
    competing_origin = bool(re.search(
        r"frameshift|frame[- ]?shift|mutation|mutant|fusion|non[- ]?coding|"
        r"noncoding|d?orf|altorf|lncrna|phosphorylat|glycosylat|citrullinat|"
        r"post[- ]?translational|移码|突变|融合|非编码|修饰",
        text, re.IGNORECASE,
    ))
    if label == "unclassified" and wild_type_peptide and not competing_origin:
        return "canonical_protein_derived"
    codon_reassignment = bool(re.search(
        r"codon\s+reassignment|alternative\s+decoding|substitutants?|"
        r"mis[- ]?incorporat(?:ion|ed)|w\s*[>→]\s*f|非遗传性|密码子重分配|替代解码",
        text, re.IGNORECASE,
    ))
    noncoding_origin = bool(re.search(
        r"(?:derived|encoded|translated|来自|来源于).{0,100}"
        r"(?:d?orf|alternative\s+open\s+reading\s+frame|altorf|lncrna|"
        r"non[- ]?coding|pseudogene|transposable\s+element|\btes\b|"
        r"非编码|隐匿阅读框|替代阅读框)",
        text, re.IGNORECASE | re.DOTALL,
    ))
    if codon_reassignment and label in {"point_mutation", "frameshift_mutation"}:
        return "protein_specific_modification"
    # Some extraction runs correctly capture a modified peptide and its
    # sequence, but leave the provisional class as ``unclassified`` because
    # the source text says ``canonical phosphopeptide`` or names the PTM
    # without using one of the controlled labels.  Promote only explicit
    # peptide-level modification wording; generic paper-level discussion of
    # phosphorylation is not sufficient.
    explicit_modification = bool(re.search(
        r"(?:phosphopeptide|phosphorylated\s+(?:peptide|epitope|antigen)|"
        r"glycosylated\s+(?:peptide|epitope|antigen)|citrullinated\s+(?:peptide|epitope|antigen)|"
        r"acetylated\s+(?:peptide|epitope|antigen)|methylated\s+(?:peptide|epitope|antigen)|"
        r"post[- ]translationally\s+modified\s+(?:peptide|epitope|antigen)|"
        r"磷酸化肽|糖基化肽|瓜氨酸化肽|乙酰化肽|甲基化肽|修饰肽)",
        text, re.IGNORECASE,
    ))
    if label == "unclassified" and explicit_modification:
        return "protein_specific_modification"
    if noncoding_origin and label in {
        "point_mutation", "frameshift_mutation", "canonical_protein_derived",
    }:
        return "noncoding_region_encoded"
    if label == "unclassified" and noncoding_origin:
        return "noncoding_region_encoded"
    # Recover explicit mutation-derived labels that older runs stored as
    # ``unclassified``.  The direct peptide/source wording is required so a
    # generic mention of mutations elsewhere in the paper cannot relabel it.
    direct_frameshift = bool(re.search(
        r"(?:frameshift|frame[- ]?shift|移码).{0,120}(?:peptide|epitope|antigen|肽)|"
        r"(?:peptide|epitope|antigen|肽).{0,120}(?:frameshift|frame[- ]?shift|移码)",
        text, re.IGNORECASE | re.DOTALL,
    ))
    if label == "unclassified" and direct_frameshift:
        return "frameshift_mutation"
    direct_point_mutation = bool(re.search(
        r"(?:mutation|mutant|missense|SNV|突变).{0,120}(?:peptide|epitope|antigen|肽)|"
        r"(?:peptide|epitope|antigen|肽).{0,120}(?:mutation|mutant|missense|SNV|突变)",
        text, re.IGNORECASE | re.DOTALL,
    ))
    if label == "unclassified" and direct_point_mutation and not direct_frameshift and not competing_origin:
        return "point_mutation"
    return label

def save_extraction_checkpoint(run_id: str, checkpoint: dict[str, Any],
                               checkpoint_key: str = "_extraction_checkpoint") -> None:
    """Persist completed document blocks while extraction is still running.

    A provider timeout or process interruption must not force the next attempt
    to submit blocks that already completed.  The checkpoint is intentionally
    kept in ``agent_runs.output_json`` so it works with the existing schema and
    remains available after an application restart.
    """
    run_key = str(run_id or "").strip()
    if not run_key or not isinstance(checkpoint, dict):
        return
    key = str(checkpoint_key or "_extraction_checkpoint").strip()
    if not key.startswith("_"):
        raise ValueError("extraction checkpoint key must be private")
    conn = connect()
    row = conn.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (run_key,)).fetchone()
    try:
        payload = json.loads(str(row[0] or "{}")) if row else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    # Extraction checkpoints and the AgentRuntime transcript share the same
    # durable output column. Merge private checkpoints instead of replacing
    # the transcript or a checkpoint written by another extraction stage.
    payload[key] = checkpoint
    conn.execute(
        "UPDATE agent_runs SET output_json=? WHERE run_id=?",
        (json.dumps(payload, ensure_ascii=False, default=str), run_key),
    )
    conn.commit()
    conn.close()

def save_execution_plan(plan_run_id: str, instruction: str, route: dict[str, Any],
                        plan: dict[str, Any], original_text: str) -> str:
    """Persist a generated plan independently from the chat transcript."""
    # Keep persistence as a hard safety boundary.  Plans may be created by
    # the GUI, a recovery script, or a future integration; none of those
    # callers should be able to store an invalid action graph that later
    # becomes executable after approval.
    _validate_execution_plan(plan)
    plan_id = stable_id("plan", plan_run_id)
    now = utc_now()
    conn = connect()
    try:
        conn.execute(
            """INSERT INTO agent_plans
            (plan_id,plan_run_id,instruction,route_json,plan_json,original_text,edited_text,status,execution_run_id,error,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(plan_id) DO UPDATE SET
                instruction=excluded.instruction, route_json=excluded.route_json,
                plan_json=excluded.plan_json, original_text=excluded.original_text,
                edited_text=excluded.edited_text, updated_at=excluded.updated_at""",
            (plan_id, plan_run_id, str(instruction), json.dumps(route, ensure_ascii=False),
             json.dumps(plan, ensure_ascii=False), str(original_text or ""), str(original_text or ""),
             "draft", "", "", now, now),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        save_plan_steps(plan_id, plan)
    except Exception as exc:
        _log_swallowed(f"save_execution_plan: step persistence failed for {plan_id}", exc)
        # The plan row and its step rows are a single recoverable artifact.
        # If step persistence fails after the parent commit, remove the
        # partial artifact so recovery cannot discover an executable plan
        # with missing or stale steps.
        cleanup = connect()
        try:
            cleanup.execute("DELETE FROM agent_plan_steps WHERE plan_id=?", (plan_id,))
            cleanup.execute("DELETE FROM agent_plans WHERE plan_id=?", (plan_id,))
            cleanup.commit()
        finally:
            cleanup.close()
        raise
    return plan_id

def list_plan_steps(plan_id: str) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM agent_plan_steps WHERE plan_id=? ORDER BY step_index",
        (plan_id,),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        for field, default in (
            ("inputs_json", []), ("outputs_json", []),
            ("depends_on_json", []), ("arguments_json", {}),
            ("input_json", None), ("output_json", None),
        ):
            value = item.get(field)
            if field in {"inputs_json", "outputs_json", "depends_on_json", "arguments_json"}:
                try:
                    item[field[:-5]] = json.loads(value or json.dumps(default, ensure_ascii=False))
                except (TypeError, ValueError, json.JSONDecodeError):
                    item[field[:-5]] = default
        result.append(item)
    return result

def update_plan_step(step_id: str, status: str | None = None,
                     input_value: Any = None, output_value: Any = None,
                     error: str | None = None, run_id: str | None = None) -> None:
    if status is not None and status not in PLAN_STEP_STATUSES:
        raise ValueError(f"Unsupported plan step status: {status}")
    fields: list[str] = []
    values: list[Any] = []
    if status is not None:
        fields.append("status=?")
        values.append(status)
        if status == "running":
            fields.append("started_at=COALESCE(started_at, ?)")
            values.append(utc_now())
        if status in {"completed", "failed", "cancelled", "paused"}:
            fields.append("finished_at=?")
            values.append(utc_now())
    if input_value is not None:
        fields.append("input_json=?")
        values.append(json.dumps(input_value, ensure_ascii=False))
    if output_value is not None:
        fields.append("output_json=?")
        values.append(json.dumps(output_value, ensure_ascii=False))
    if error is not None:
        fields.append("error=?")
        values.append(str(error))
    if run_id is not None:
        fields.append("run_id=?")
        values.append(str(run_id))
    if not fields:
        return
    fields.append("updated_at=?")
    values.append(utc_now())
    values.append(step_id)
    conn = connect()
    conn.execute(f"UPDATE agent_plan_steps SET {', '.join(fields)} WHERE step_id=?", tuple(values))
    conn.commit()
    conn.close()

def check_plan_pause(plan_id: str) -> None:
    if not plan_id:
        return
    conn = connect()
    row = conn.execute("SELECT pause_requested,cancel_requested FROM agent_plans WHERE plan_id=?", (plan_id,)).fetchone()
    conn.close()
    if row and int(row["cancel_requested"] or 0):
        update_execution_plan(plan_id, status="cancelled", error="用户请求取消计划")
        raise PlanCancelled(f"计划已在安全检查点取消：{plan_id}")
    if row and int(row["pause_requested"] or 0):
        update_execution_plan(plan_id, status="paused")
        raise PlanPaused(f"计划已在安全检查点暂停：{plan_id}")

def get_execution_plan(plan_id: str = "", plan_run_id: str = "") -> dict[str, Any]:
    conn = connect()
    if plan_id:
        row = conn.execute("SELECT * FROM agent_plans WHERE plan_id=?", (plan_id,)).fetchone()
    elif plan_run_id:
        row = conn.execute("SELECT * FROM agent_plans WHERE plan_run_id=?", (plan_run_id,)).fetchone()
    else:
        row = None
    conn.close()
    return dict(row) if row else {}

def _decode_json_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]

def stage_candidate_observations(run_id: str, study_id: str, proposals: list[dict[str, Any]],
                                 data_profile: str = "peptide_observation") -> list[str]:
    """Group paper field proposals into pending observation candidates.

    This is deliberately a staging operation. It never writes to the formal
    observations table and never changes a proposal's approval state.
    """
    profile = literature_data_profile(data_profile)
    profile_key = str(profile["key"])
    groups: dict[str, list[dict[str, Any]]] = {}
    for index, proposal in enumerate(proposals or []):
        entity_id = str(proposal.get("entity_id") or "").strip()
        if str(proposal.get("entity_type") or "").strip() == "experimental_observation":
            entity_id = str(proposal.get("parent_entity_id") or entity_id).strip()
        if not entity_id:
            entity_id = stable_id("paper_entity", f"{run_id}|{index}")
        groups.setdefault(entity_id, []).append(proposal)
    if not groups:
        return []

    conn = connect()
    run_row = conn.execute(
        "SELECT status,output_json FROM agent_runs WHERE run_id=?", (str(run_id or ""),)
    ).fetchone()
    run_is_complete = bool(run_row and str(run_row["status"] or "").strip().lower() == "completed")
    if run_is_complete and run_row:
        try:
            run_output = json.loads(str(run_row["output_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            run_output = {}
        if isinstance(run_output, dict):
            if run_output.get("model_chunk_failures"):
                run_is_complete = False
            checkpoint = run_output.get("_extraction_checkpoint")
            if isinstance(checkpoint, dict):
                total_blocks = int(checkpoint.get("total_blocks") or 0)
                complete_blocks = 0
                for block in checkpoint.get("completed_blocks", []):
                    stages = block.get("stages") if isinstance(block, dict) else None
                    if isinstance(stages, dict) and all(
                        stage_key in stages for stage_key in (
                            "peptide_identity", "peptide_context", "experiment_results",
                        )
                    ):
                        complete_blocks += 1
                run_is_complete = run_is_complete and total_blocks > 0 and complete_blocks >= total_blocks
    study = conn.execute("SELECT * FROM studies WHERE study_id=?", (study_id,)).fetchone() if study_id else None
    journal = str(study["journal"] or "") if study else ""
    source_reference = str(study["pmid"] or study["doi"] or study_id or "") if study else str(study_id or "")
    source_article = str(study["title"] or "").strip() if study else ""
    source_pmid = str(study["pmid"] or "").strip() if study else ""
    source_journal = str(study["journal"] or "").strip() if study else ""
    source_label = " | ".join((
        f"PMID: {source_pmid}" if source_pmid else (source_reference or "PMID: 未记录"),
        f"文章: {source_article or '未记录'}",
        f"期刊: {source_journal or '未记录'}",
    ))
    candidate_ids: list[str] = []
    for entity_id, items in groups.items():
        payload: dict[str, Any] = {
            "entity_id": entity_id,
            "study_id": study_id,
            "data_profile": profile_key,
            "source_type": "literature",
            "journal": journal,
            "source_reference": source_reference,
            "source_article": source_article or source_reference,
            "source_pmid": source_pmid,
            "source_title": source_article,
            "source_journal": source_journal,
            "source_article_label": source_label,
        }
        evidence_ids: list[str] = []
        has_evidence_locator = False
        for item in items:
            field = _candidate_payload_field(str(item.get("field_name", "")))
            value = item.get("proposed_value")
            payload[field] = value
            if str(item.get("locator") or "").strip():
                has_evidence_locator = True
            if field in {"provisional_class", "confirmed_class", "classification_status", "classification_basis",
                         "classification_confidence", "classification_evidence_ids", "classification_locator",
                         "classification_quote", "classification_rationale", "original_origin_text"}:
                # Keep the field-level provenance visible on the observation
                # payload as well as in field_proposals.
                if field == "provisional_class":
                    payload["classification_locator"] = str(item.get("locator") or payload.get("classification_locator") or "")
                    payload["classification_rationale"] = str(item.get("rationale") or payload.get("classification_rationale") or "")
                    if item.get("quote"):
                        payload["classification_quote"] = str(item.get("quote"))
                    payload["classification_evidence_ids"] = list(item.get("evidence_ids") or [])
            if field in {"mutation_evidence_scope", "mutation_evidence_ids", "mutation_locator",
                         "mutation_quote", "mutation_rationale"}:
                # Mirror the mutation-specific triad onto the observation
                # payload so group-level origin text cannot masquerade as a
                # per-peptide mutation->peptide relation downstream.
                payload["mutation_locator"] = str(item.get("locator") or payload.get("mutation_locator") or "")
                payload["mutation_quote"] = str(item.get("quote") or payload.get("mutation_quote") or "")
                payload["mutation_evidence_ids"] = list(item.get("evidence_ids") or payload.get("mutation_evidence_ids") or [])
                # Three-stage extraction returns a flat proposals array where
                # the scope decision lives in the proposal's rationale rather
                # than in a separate mutation_rationale field.  Mirror it so
                # the reasoning is not lost in the staged observation.
                if not str(payload.get("mutation_rationale") or "").strip():
                    payload["mutation_rationale"] = str(item.get("rationale") or "").strip()
            for evidence_id in item.get("evidence_ids", []) or []:
                if str(evidence_id) and str(evidence_id) not in evidence_ids:
                    evidence_ids.append(str(evidence_id))
        # A peptide observation is valid even when the paper does not report
        # a TCR or MHC.  It must, however, contain an explicit peptide value;
        # paper-level metadata and evidence-only entities are not peptide
        # observations.  Keep both canonical names so downstream views can
        # use the historical ``peptide`` field and the explicit sequence name.
        if profile_key == "peptide_observation":
            # Models sometimes use ``peptide`` for a descriptive label (for
            # example ``TGFBR2(-1) peptide``) while returning the actual amino
            # acid sequence in ``peptide_sequence``. Prefer the explicit
            # sequence, then fall back to the historical field only when it
            # passes the same strict sequence validation.
            peptide_candidates = [payload.get("peptide_sequence"), payload.get("peptide")]
            peptide_value = ""
            payload_text = json.dumps(payload, ensure_ascii=False)
            for candidate in peptide_candidates:
                if isinstance(candidate, (list, tuple)):
                    candidate = candidate[0] if candidate else ""
                candidate_text = str(candidate or "").strip()
                if candidate_text and _is_plausible_peptide_value(candidate_text, payload_text):
                    peptide_value = candidate_text
                    break
            if not peptide_value:
                continue
            if not peptide_value or peptide_value.lower() in {"null", "none", "unknown", "未提取", "未报告"}:
                continue
            payload["peptide"] = peptide_value
            payload.setdefault("peptide_sequence", peptide_value)
            # A retry can replace an earlier descriptive value with the
            # verified amino-acid sequence; clear the stale quarantine marker.
            payload.pop("invalid_sequence_reason", None)
            if not payload.get("peptide_length") and peptide_value:
                payload["peptide_length"] = len(re.sub(r"\s+", "", peptide_value))
            payload["peptide_key"] = stable_id(
                "peptide", re.sub(r"\s+", "", peptide_value).upper()
            )
            payload["observation_key"] = stable_id(
                "peptide_observation", f"{study_id}|{entity_id}"
            )
            supplied_class = _normalise_peptide_classification(
                payload.get("provisional_class") or payload.get("classification") or payload.get("antigen_class"),
                payload.get("original_origin_text") or payload.get("antigen_origin"),
            )
            payload["extraction_status"] = _normalise_extraction_status(
                payload.get("extraction_status"),
                "completed" if run_is_complete and evidence_ids and has_evidence_locator else "incomplete",
            )
            if not payload.get("classification_status"):
                payload["classification_status"] = (
                    "unresolved" if supplied_class == "unclassified" else "pending"
                )
        else:
            payload["extraction_status"] = _normalise_extraction_status(
                payload.get("extraction_status"),
                "completed" if run_is_complete and evidence_ids and has_evidence_locator else "incomplete",
            )
        classification = _classification_fields(payload)
        payload.update(classification)
        mutation_evidence = _mutation_evidence_fields(payload)
        payload.update(mutation_evidence)
        # Keep the legacy field populated for older browser filters, while
        # making the v1 taxonomy authoritative for new literature records.
        payload["antigen_class"] = _normalise_antigen_class(
            payload.get("antigen_class", ""), payload.get("antigen_description", ""),
        )
        payload["antigen_evidence_tags"] = _normalise_antigen_evidence_tags(
            payload.get("antigen_evidence_tags", ""), payload.get("antigen_description", ""),
        )
        pair_values = [
            str(payload.get("tcr_alpha_cdr3") or "").strip(),
            str(payload.get("tcr_beta_cdr3") or "").strip(),
            str(payload.get("peptide") or "").strip(),
            str(payload.get("mhc_allele") or "").strip(),
        ]
        pair_key = stable_id("pair", "|".join(pair_values)) if any(pair_values) else ""
        payload["pair_key"] = pair_key
        candidate_id = stable_id("candidate_observation", f"{run_id}|{entity_id}")
        # INSERT OR REPLACE rebuilds the whole row.  A re-staged run must not
        # erase a human decision, so carry the review/human fields forward.
        existing = conn.execute(
            "SELECT review_status,reviewer,review_notes,reviewed_at,confirmed_class,"
            "classification_status,record_status FROM candidate_observations WHERE candidate_id=?",
            (candidate_id,),
        ).fetchone()
        human_review = dict(existing) if existing else {}
        classification_values = _classification_fields(payload)
        for key in ("confirmed_class", "classification_status"):
            if human_review.get(key):
                classification_values[key] = human_review[key]
        conn.execute(
            """INSERT OR REPLACE INTO candidate_observations
            (candidate_id,run_id,study_id,data_profile,extraction_status,source_type,source_database,journal,source_reference,pair_key,
             provisional_class,confirmed_class,classification_status,classification_basis,classification_confidence,
             classification_evidence_ids,classification_locator,classification_quote,classification_rationale,
             original_origin_text,classification_version,mutation_evidence_scope,mutation_evidence_ids,mutation_locator,
             mutation_quote,mutation_rationale,payload_json,evidence_ids,review_status,reviewer,review_notes,reviewed_at,record_status,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (candidate_id, run_id, study_id, profile_key, payload["extraction_status"], "literature", "literature", journal,
             source_reference, pair_key, classification_values["provisional_class"], classification_values["confirmed_class"],
             classification_values["classification_status"], classification_values["classification_basis"],
             classification_values["classification_confidence"], json.dumps(classification_values["classification_evidence_ids"], ensure_ascii=False),
             classification_values["classification_locator"], classification_values["classification_quote"],
             classification_values["classification_rationale"], classification_values["original_origin_text"],
             classification_values["classification_version"], payload["mutation_evidence_scope"],
             json.dumps(payload["mutation_evidence_ids"], ensure_ascii=False), payload["mutation_locator"],
             payload["mutation_quote"], payload["mutation_rationale"], json.dumps(payload, ensure_ascii=False),
             json.dumps(evidence_ids, ensure_ascii=False),
             human_review.get("review_status") or "pending", human_review.get("reviewer") or "",
             human_review.get("review_notes") or "", human_review.get("reviewed_at"),
             human_review.get("record_status") or ACTIVE_RECORD_STATUS, utc_now()),
        )
        _register_peptide_observation_entity(conn, payload, candidate_id, run_id)
        # Keep the normalized peptide identity in the staged payload shown to
        # reviewers and in the eventual formal observation.
        conn.execute(
            "UPDATE candidate_observations SET payload_json=?,extraction_status=?,provisional_class=?,confirmed_class=?,classification_status=?,"
            "classification_basis=?,classification_confidence=?,classification_evidence_ids=?,classification_locator=?,"
            "classification_quote=?,classification_rationale=?,original_origin_text=?,classification_version=? WHERE candidate_id=?",
            (json.dumps(payload, ensure_ascii=False), payload["extraction_status"], classification_values.get("provisional_class"),
             classification_values.get("confirmed_class"), classification_values.get("classification_status"),
             classification_values.get("classification_basis"), classification_values.get("classification_confidence"),
             json.dumps(classification_values.get("classification_evidence_ids") or [], ensure_ascii=False),
             classification_values.get("classification_locator"), classification_values.get("classification_quote"),
             classification_values.get("classification_rationale"), classification_values.get("original_origin_text"),
             classification_values.get("classification_version"), candidate_id),
        )
        if profile_key == "peptide_observation":
            _attach_peptide_origin_classifier(conn, candidate_id, payload, study_id, evidence_ids)
        candidate_ids.append(candidate_id)
    dedup = deduplicate_peptide_candidates(conn, study_id if profile_key == "peptide_observation" else "")
    candidate_ids = list(dict.fromkeys(dedup.get("id_map", {}).get(value, value) for value in candidate_ids))
    conn.commit()
    conn.close()
    return candidate_ids

def _mutation_mapping_scope_of(row: dict[str, Any]) -> str:
    scope = str(row.get("mutation_evidence_scope") or "").strip().lower()
    payload = row.get("payload")
    if not scope and isinstance(payload, dict):
        scope = str(payload.get("mutation_evidence_scope") or "").strip().lower()
    return scope

def _mutation_mapping_triad_of(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}

    def pick(name: str) -> Any:
        value = row.get(name)
        if value in (None, ""):
            value = payload.get(name)
        return value

    ids = pick("mutation_evidence_ids")
    if isinstance(ids, str):
        try:
            ids = json.loads(ids or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            ids = []
    if not isinstance(ids, list):
        ids = []
    ids = [str(item).strip() for item in ids if str(item).strip()]
    locator = str(pick("mutation_locator") or "").strip()
    quote = str(pick("mutation_quote") or "").strip()
    return {
        "mutation_evidence_ids": ids,
        "mutation_locator": locator,
        "mutation_quote": quote,
        "complete": bool(ids and locator and quote),
    }

def count_local_records(dataset: str, query: str = "", source: str = "",
                        source_type: str = "", journal: str = "",
                        evidence_tags: list[str] | None = None,
                        review_status: str = "", antigen_class: str = "",
                        antigen_evidence_tags: list[str] | None = None,
                        tag_match_mode: str = "all") -> int:
    """Count records using the same filters as the local data browser."""
    dataset = str(dataset or "master")
    if dataset == "master":
        # Literature observations are stored in SQLite rather than the
        # imported master CSV.  Keep the dataset selector stable, but bridge
        # the literature source filter to those local observation layers.
        if source_type.strip() == "literature":
            result = search_literature_observation_page(
                query, source, 1, 0, journal, evidence_tags, review_status,
                antigen_class, antigen_evidence_tags, tag_match_mode,
            )
            return int(result.get("total_count") or 0)
        if not DATA.exists():
            return 0
        if not any((query.strip(), source.strip(), source_type.strip(), journal.strip(),
                    evidence_tags, review_status.strip(), antigen_class.strip(),
                    antigen_evidence_tags)):
            # Fast path for the default browser view.  Prefer the compact
            # SQLite index (built by _ensure_master_record_index) over parsing
            # the ~880 MB CSV; fall back to a streaming CSV count if unavailable.
            try:
                fast_conn = _ensure_master_record_index()
                if fast_conn is not None:
                    total = fast_conn.execute("SELECT COUNT(*) FROM master_records").fetchone()[0]
                    fast_conn.close()
                    return int(total)
            except Exception:
                pass
            with DATA.open("r", encoding="utf-8-sig", newline="") as handle:
                return sum(1 for _ in csv.DictReader(handle))
        # Use the same indexed table and the same LIKE-substring query semantics
        # as search_records. Streaming the CSV for every keystroke took ~18s and
        # made the browser feel frozen; the index answers in milliseconds. Count
        # must agree with the rows search_records returns, so both apply the
        # identical SQL clauses plus the same _tags_match post-filter.
        idx_conn = None
        try:
            idx_conn = _ensure_master_record_index()
        except Exception as exc:
            # Fall back to a CSV scan so the browser stays usable; record why
            # the fast index was unavailable instead of failing silently.
            _log_swallowed("count_local_records: master index unavailable, falling back to CSV", exc)
            idx_conn = None
        if idx_conn is not None:
            try:
                usecols = list(MASTER_INDEX_COLUMNS)
                clauses: list[str] = []
                params: list[Any] = []
                if source.strip():
                    clauses.append("source_database=?")
                    params.append(source.strip())
                if source_type.strip():
                    clauses.append("source_type=?")
                    params.append(source_type.strip())
                if journal.strip():
                    clauses.append("lower(journal) LIKE ?")
                    params.append(f"%{journal.strip().lower()}%")
                if antigen_class.strip():
                    clauses.append("antigen_class=?")
                    params.append(antigen_class.strip())
                for field, requested in (("evidence_tags", evidence_tags), ("antigen_evidence_tags", antigen_evidence_tags)):
                    requested_values = [str(tag).lower() for tag in (requested or []) if str(tag).strip()]
                    if requested_values:
                        tag_clauses = [f"lower({field}) LIKE ?" for _ in requested_values]
                        joiner = " OR " if str(tag_match_mode or "all").lower() == "any" else " AND "
                        clauses.append("(" + joiner.join(tag_clauses) + ")")
                        params.extend(f"%{tag}%" for tag in requested_values)
                query_value = query.strip().lower()
                if query_value:
                    token = f"%{query_value}%"
                    clauses.append("(" + " OR ".join(f"lower({field}) LIKE ?" for field in usecols) + ")")
                    params.extend([token] * len(usecols))
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                # Only fetch/parse tag columns when a tag filter is actually
                # active; otherwise a plain COUNT(*) is far faster on 845k rows.
                has_tag_filter = bool(
                    [t for t in (evidence_tags or []) if str(t).strip()]
                    or [t for t in (antigen_evidence_tags or []) if str(t).strip()]
                )
                if not has_tag_filter:
                    total = idx_conn.execute(
                        f"SELECT COUNT(*) FROM master_records {where}", tuple(params)
                    ).fetchone()[0]
                    return int(total)
                check_cols = ",".join(["evidence_tags", "antigen_evidence_tags"])
                cand_rows = idx_conn.execute(
                    f"SELECT {check_cols} FROM master_records {where}", tuple(params)
                ).fetchall()
                total = sum(
                    1 for row in cand_rows
                    if _tags_match(evidence_tags, row["evidence_tags"], tag_match_mode)
                    and _tags_match(antigen_evidence_tags, row["antigen_evidence_tags"], tag_match_mode)
                )
                return int(total)
            except Exception:
                pass
            finally:
                idx_conn.close()
        # Fallback: stream the CSV if the index is unavailable.
        count = 0
        usecols = list(MASTER_INDEX_COLUMNS)
        query_value = query.strip().lower()
        with DATA.open("r", encoding="utf-8-sig", newline="") as handle:
            for raw in csv.DictReader(handle):
                row = {key: str(raw.get(key, "") or "") for key in usecols}
                if source and row["source_database"] != source:
                    continue
                if source_type and row["source_type"] != source_type:
                    continue
                if journal and journal.lower() not in row["journal"].lower():
                    continue
                if antigen_class and row["antigen_class"] != antigen_class:
                    continue
                if not _tags_match(evidence_tags, row["evidence_tags"], tag_match_mode):
                    continue
                if not _tags_match(antigen_evidence_tags, row["antigen_evidence_tags"], tag_match_mode):
                    continue
                if query_value and not any(query_value in row[key].lower() for key in usecols):
                    continue
                count += 1
        return count

    conn = connect()
    clauses: list[str] = []
    params: list[Any] = []
    if dataset == "imported":
        table = "imported_records r JOIN import_batches b ON b.batch_id=r.batch_id"
        if query.strip():
            needle = f"%{query.strip().lower()}%"
            clauses.append("(lower(r.raw_json) LIKE ? OR lower(r.normalized_json) LIKE ? OR lower(r.source_record_id) LIKE ? OR lower(r.pair_key) LIKE ?)")
            params.extend([needle, needle, needle, needle])
        if source.strip():
            clauses.append("COALESCE(r.source_database,b.source_database)=?")
            params.append(source.strip())
        if source_type.strip():
            clauses.append("r.source_type=?")
            params.append(source_type.strip())
        if journal.strip():
            clauses.append("lower(r.journal) LIKE ?")
            params.append(f"%{journal.strip().lower()}%")
        if review_status.strip():
            clauses.append("r.review_status=?")
            params.append(review_status.strip())
        if antigen_class.strip():
            clauses.append("lower(r.normalized_json) LIKE ?")
            params.append(f'%\"antigen_class\": \"{antigen_class.strip().lower()}\"%')
        rows = conn.execute(
            f"SELECT r.evidence_tags,r.normalized_json,r.journal FROM {table} "
            + (f"WHERE {' AND '.join(clauses)}" if clauses else ""), tuple(params)
        ).fetchall()
        conn.close()
        count = 0
        for row in rows:
            try:
                normalized = json.loads(row["normalized_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                normalized = {}
            if journal and journal.strip().lower() not in str(row["journal"] or "").lower():
                continue
            if not _tags_match(evidence_tags, row["evidence_tags"], tag_match_mode):
                continue
            if not _tags_match(antigen_evidence_tags, normalized.get("antigen_evidence_tags"), tag_match_mode):
                continue
            count += 1
        return count

    if dataset in {"literature", "literature_candidates"}:
        conn.close()
        result = search_literature_candidates_page(
            query, source, 1, 0, source_type or "literature", journal,
            evidence_tags, review_status, antigen_class, antigen_evidence_tags,
            tag_match_mode,
        )
        return int(result.get("total_count") or 0)

    if dataset == "candidate_observations":
        conn.close()
        result = search_candidate_observations_page(
            query, source, 1, 0, source_type or "literature", journal,
            evidence_tags, review_status, antigen_class, antigen_evidence_tags,
            tag_match_mode,
        )
        return int(result.get("total_count") or 0)

    if dataset == "observations":
        table = "observations o"
        if query.strip():
            needle = f"%{query.strip().lower()}%"
            clauses.append("(lower(o.payload_json) LIKE ? OR lower(o.source_record_id) LIKE ? OR lower(o.pair_key) LIKE ? OR lower(o.observation_id) LIKE ?)")
            params.extend([needle, needle, needle, needle])
        if source.strip():
            clauses.append("o.source_database=?")
            params.append(source.strip())
        if source_type.strip():
            clauses.append("lower(o.payload_json) LIKE ?")
            params.append(f'%\"source_type\": \"{source_type.strip().lower()}\"%')
        if journal.strip():
            clauses.append("lower(o.payload_json) LIKE ?")
            params.append(f"%{journal.strip().lower()}%")
        if antigen_class.strip():
            class_value = antigen_class.strip().lower()
            clauses.append("(lower(o.payload_json) LIKE ? OR lower(o.payload_json) LIKE ? OR lower(o.payload_json) LIKE ?)")
            params.extend([
                f'%\"antigen_class\": \"{class_value}\"%',
                f'%\"provisional_class\": \"{class_value}\"%',
                f'%\"confirmed_class\": \"{class_value}\"%',
            ])
        rows = conn.execute(
            f"SELECT o.payload_json FROM {table} "
            + (f"WHERE {' AND '.join(clauses)}" if clauses else ""), tuple(params)
        ).fetchall()
        conn.close()
        count = 0
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            if source_type and str(payload.get("source_type") or "database") != source_type:
                continue
            if journal and journal.strip().lower() not in str(payload.get("journal") or "").lower():
                continue
            if not _tags_match(evidence_tags, payload.get("evidence_tags"), tag_match_mode):
                continue
            if not _tags_match(antigen_evidence_tags, payload.get("antigen_evidence_tags"), tag_match_mode):
                continue
            if antigen_class and antigen_class not in {
                str(payload.get("antigen_class") or ""), str(payload.get("provisional_class") or ""),
                str(payload.get("confirmed_class") or ""),
            }:
                continue
            count += 1
        return count

    conn.close()
    return 0

def get_pair_group(pair_key: str, limit: int = 1000) -> list[dict[str, str]]:
    master = [row for row in search_records(pair_key, limit=limit) if row.get("dedup_pair_key") == pair_key]
    imported = [row for row in search_imported_records(pair_key, limit=limit) if row.get("dedup_pair_key") == pair_key]
    formal = [row for row in search_observations(pair_key, limit=limit) if row.get("dedup_pair_key") == pair_key]
    pending_result = search_candidate_observations_page(
        query=pair_key, limit=limit, offset=0, source_type="", review_status="",
    )
    pending = [
        row for row in pending_result.get("rows", [])
        if str(row.get("dedup_pair_key") or "") == str(pair_key)
    ]
    return (master + imported + formal + pending)[:limit]

def search_all_records(query: str, source: str = "", limit: int = 100, offset: int = 0,
                       antigen_class: str = "", antigen_evidence_tags: list[str] | None = None) -> list[dict[str, str]]:
    """Search formal, imported, and candidate observations without hiding review state."""
    master = search_records(
        query, source, limit + max(0, offset), 0,
        antigen_class=antigen_class, antigen_evidence_tags=antigen_evidence_tags,
    )
    imported = search_imported_records(query, source, limit + max(0, offset), 0, antigen_class=antigen_class, antigen_evidence_tags=antigen_evidence_tags)
    formal = search_observations(query, source, limit + max(0, offset), 0, antigen_class=antigen_class, antigen_evidence_tags=antigen_evidence_tags)
    pending_result = search_candidate_observations_page(
        query=query, source=source, limit=limit + max(0, offset), offset=0,
        source_type="", review_status="",
        antigen_class=antigen_class, antigen_evidence_tags=antigen_evidence_tags,
    )
    pending = pending_result.get("rows", []) if isinstance(pending_result, dict) else []
    return (master + imported + formal + pending)[max(0, offset):max(0, offset) + limit]

def search_pubmed_articles(term: str, retmax: int = 20, retstart: int = 0,
                           mindate: str = "", maxdate: str = "",
                           progress_callback=None,
                           pause_callback=None,
                           cancel_callback=None) -> list[dict[str, Any]]:
    """Search PubMed and return selectable paper metadata for the GUI."""
    query = str(term or "").strip()
    if not query:
        return []

    def wait_for_controls() -> bool:
        """Honor Worker controls between network requests."""
        while callable(pause_callback) and pause_callback():
            if callable(cancel_callback) and cancel_callback():
                return False
            time.sleep(0.1)
        return not (callable(cancel_callback) and cancel_callback())

    def emit(status: str, detail: str) -> None:
        if callable(progress_callback):
            try:
                progress_callback({
                    "stage": "source_search", "source": "pubmed",
                    "title": "检索 PubMed", "status": status, "detail": detail,
                })
            except DownloadCancelled:
                raise
            except DownloadCancelled:
                raise
            except Exception:
                pass
    emit("running", "正在查询 PubMed 文献编号")
    if not wait_for_controls():
        emit("cancelled", "已停止 PubMed 检索")
        return []
    ids = search_pubmed(query, max(1, min(int(retmax), 100)), retstart, mindate, maxdate)
    if not wait_for_controls():
        emit("cancelled", "已停止 PubMed 检索")
        return []
    if not ids:
        emit("completed", "PubMed 没有返回匹配记录")
        return []
    emit("running", f"已找到 {len(ids)} 个 PMID，正在读取文章元数据")
    if not wait_for_controls():
        emit("cancelled", "已停止 PubMed 检索")
        return []
    response = requests.get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        params={"db": "pubmed", "id": ",".join(ids), "retmode": "json"},
        timeout=30,
    )
    response.raise_for_status()
    if not wait_for_controls():
        emit("cancelled", "已停止 PubMed 检索")
        return []
    result = response.json().get("result", {})
    pmc_by_pmid: dict[str, str] = {}
    try:
        # ELink may group several input PMIDs into one linkset and return a
        # shorter PMCID list. Pairing the first PMID with the first PMCID can
        # silently bind a different paper. ID conversion preserves each
        # record's requested-id, so use it as the primary mapping source.
        idconv_response = requests.get(
            "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
            params={"ids": ",".join(ids), "format": "json", "versions": "no"},
            headers={"User-Agent": "TCR-pMHC-Workbench/1.0"}, timeout=30,
        )
        idconv_response.raise_for_status()
        for item in idconv_response.json().get("records", []) or []:
            pmid = str(item.get("requested-id") or item.get("pmid") or "").strip()
            pmcid = str(item.get("pmcid") or "").strip()
            if pmid and pmcid:
                pmc_by_pmid[pmid] = pmcid.removeprefix("PMC")
    except Exception:
        pmc_by_pmid = {}
    if callable(cancel_callback) and cancel_callback():
        return []
    if not pmc_by_pmid:
        # Compatibility fallback for older NCBI deployments that do not
        # return ID-conversion records. Only trust an ELink group when it has
        # exactly one input PMID; grouped linksets are ambiguous by design.
        try:
            if not wait_for_controls():
                emit("cancelled", "已停止 PubMed 检索")
                return []
            link_response = requests.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi",
                params={"dbfrom": "pubmed", "db": "pmc", "id": ",".join(ids), "retmode": "json"},
                timeout=30,
            )
            link_response.raise_for_status()
            linksets = link_response.json().get("linksets", [])
            for linkset in linksets:
                input_ids = [str(value).strip() for value in (linkset.get("ids") or []) if str(value).strip()]
                if len(input_ids) != 1:
                    continue
                pmid = input_ids[0]
                for database in linkset.get("linksetdbs", []) or []:
                    if str(database.get("dbto", "")).lower() != "pmc":
                        continue
                    links = database.get("links", []) or []
                    if links:
                        pmc_value = str(links[0])
                        pmc_by_pmid[pmid] = pmc_value.removeprefix("PMC")
                        break
        except Exception:
            # OA discovery is an enhancement; metadata search remains usable
            # if NCBI's secondary link endpoint is unavailable.
            pmc_by_pmid = {}
    articles = []
    for pmid in ids:
        item = result.get(str(pmid), {})
        if not item:
            continue
        pmc_id = pmc_by_pmid.get(str(pmid), "")
        articles.append({
            "pmid": str(pmid),
            "title": str(item.get("title", "")),
            "journal": str(item.get("fulljournalname", "")),
            "year": str(item.get("pubdate", "")),
            "authors": ", ".join(str(author.get("name", "")) for author in item.get("authors", [])[:5]),
            "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            # Keep an evidence-ready abstract endpoint even when PubMed has
            # no PMC link.  The batch extractor can use it only when the user
            # explicitly enables abstract download/processing.
            "abstract_url": pubmed_abstract_url(str(pmid)),
            "fulltext_url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{pmc_id}/pdf/" if pmc_id else "",
            "fulltext_urls": [
                f"https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{pmc_id}/pdf/"
            ] if pmc_id else [],
            "pmcid": f"PMC{pmc_id}" if pmc_id else "",
            "open_access": bool(pmc_id),
        })
    emit("completed", f"PubMed 返回 {len(articles)} 篇可显示论文")
    return articles

def filter_unprocessed_literature_items(items: list[dict[str, Any]] | None,
                                       data_profile: str = "peptide_observation",
                                       exclude_running: bool = True,
                                       exclude_cached: bool = False) -> list[dict[str, Any]]:
    """Keep papers that have not completed the selected extraction profile.

    A completed extraction is excluded from discovery results. Failed, skipped,
    paused and cancelled papers remain eligible so the next extraction run can
    retry them. Papers currently running are excluded to prevent duplicate
    submissions while a worker is still active. When ``exclude_cached`` is
    true, records already present in ``literature_candidates`` are also
    excluded; this is used by discovery so repeating a search only adds new
    papers instead of rediscovering the existing pending queue.
    """
    rows = [item for item in (items or []) if isinstance(item, dict)]
    if not rows:
        return []
    candidate_ids = [_literature_item_candidate_id(item) for item in rows]
    known_ids = [candidate_id for candidate_id in candidate_ids if candidate_id]
    statuses: dict[str, str] = {}
    cached_ids: set[str] = set()
    if known_ids:
        profile_key = literature_processing_profile(data_profile)
        conn = connect()
        # Keep each IN clause below SQLite's older 999-variable default. The
        # global unprocessed pool can contain thousands of candidates.
        result = []
        for start in range(0, len(known_ids), 500):
            chunk = known_ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            result.extend(conn.execute(
                f"SELECT candidate_id,status FROM literature_processing_state "
                f"WHERE data_profile=? AND candidate_id IN ({placeholders})",
                (profile_key, *chunk),
            ).fetchall())
            if exclude_cached:
                cached_ids.update(
                    str(row[0]) for row in conn.execute(
                        f"SELECT candidate_id FROM literature_candidates "
                        f"WHERE candidate_id IN ({placeholders})",
                        tuple(chunk),
                    ).fetchall()
                    if str(row[0] or "").strip()
                )
        conn.close()
        statuses = {str(row["candidate_id"]): str(row["status"] or "pending").lower() for row in result}
    excluded = {"completed"}
    if exclude_running:
        excluded.add("running")
    return [
        item for item, candidate_id in zip(rows, candidate_ids)
        if (
            (not candidate_id or candidate_id not in cached_ids)
            and (not candidate_id or statuses.get(candidate_id, "pending") not in excluded)
        )
    ]

def search_europepmc_articles(term: str, page: int = 1, page_size: int = 100,
                              mindate: str = "", maxdate: str = "") -> list[dict[str, Any]]:
    """Search Europe PMC, including open full-text links when available."""
    query = str(term or "").strip()
    if not query:
        return []
    date_query = []
    if mindate:
        date_query.append(f"FIRST_PDATE:[{mindate} TO *]")
    if maxdate:
        date_query.append(f"FIRST_PDATE:[* TO {maxdate}]")
    if date_query:
        query = f"({query}) AND {' AND '.join(date_query)}"
    response = requests.get(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        params={"query": query, "format": "json", "page": max(1, int(page)),
                "pageSize": max(1, min(int(page_size), 1000)), "resultType": "core"},
        timeout=30,
    )
    response.raise_for_status()
    results = response.json().get("resultList", {}).get("result", [])
    output = []
    for item in results:
        pmid = str(item.get("pmid", "") or "")
        pmcid = str(item.get("pmcid", "") or item.get("pmc", "") or "")
        doi = str(item.get("doi", "") or "")
        external_id = pmid or doi or str(item.get("id", ""))
        if not external_id:
            continue
        links = item.get("fullTextUrlList", {}).get("fullTextUrl", []) or []
        if isinstance(links, dict):
            links = [links]
        fulltext_url = ""
        accessible_links = [
            link for link in links
            if str(link.get("url", "")) and str(link.get("availability", "")).lower() in {"free", "open access"}
        ]
        # Prefer a real PDF or XML document over a JavaScript/HTML landing
        # page.  The latter is still a fallback when no downloadable file is
        # advertised by the index.
        accessible_links.sort(key=lambda link: {
            "pdf": 0, "xml": 1, "html": 2, "doi": 3,
        }.get(str(link.get("documentStyle", "")).lower(), 4))
        if accessible_links:
            fulltext_url = str(accessible_links[0].get("url", ""))
        # Keep the advertised link in metadata, but expose a REST XML URL as
        # the primary download target when a PMCID is known.  Downloader
        # fallbacks still retain every advertised URL for provenance.
        advertised_fulltext_url = fulltext_url
        if pmcid and fulltext_url:
            fulltext_url = _europepmc_download_urls(pmcid, fulltext_url)[0]
        output.append({
            "source": "europepmc",
            "external_id": external_id,
            "pmid": pmid,
            "doi": doi,
            "pmcid": pmcid,
            "title": str(item.get("title", "")),
            "journal": str(item.get("journalTitle", "")),
            "year": _year_from_date(item.get("firstPublicationDate") or item.get("pubYear")),
            "authors": str(item.get("authorString", "")),
            "abstract_text": str(item.get("abstractText", "") or ""),
            "abstract_url": pubmed_abstract_url(pmid) if pmid else "",
            "fulltext_url": fulltext_url,
            "advertised_fulltext_url": advertised_fulltext_url,
            "fulltext_urls": _europepmc_download_urls(pmcid, advertised_fulltext_url),
            "open_access": bool(fulltext_url),
        })
    return output

def search_openalex_articles(term: str, page: int = 1, per_page: int = 100,
                             mindate: str = "", maxdate: str = "") -> list[dict[str, Any]]:
    """Search OpenAlex works and keep only metadata and openly advertised locations."""
    query = str(term or "").strip()
    if not query:
        return []
    filters = []
    if mindate:
        filters.append(f"from_publication_date:{mindate}")
    if maxdate:
        filters.append(f"to_publication_date:{maxdate}")
    response = requests.get(
        "https://api.openalex.org/works",
        params={"search": query, "page": max(1, int(page)),
                "per-page": max(1, min(int(per_page), 200)),
                "filter": ",".join(filters) if filters else None},
        headers={"User-Agent": "TCR-pMHC-Workbench/1.0"}, timeout=30,
    )
    response.raise_for_status()
    output = []
    for item in response.json().get("results", []):
        ids = item.get("ids") or {}
        doi = str(ids.get("doi", "") or item.get("doi", "") or "").replace("https://doi.org/", "").lower()
        pmid_url = str(ids.get("pmid", "") or "")
        pmid_match = re.search(r"(?:pubmed|pmc)/(\d+)", pmid_url, re.I)
        pmid = pmid_match.group(1) if pmid_match else ""
        external_id = doi or pmid or str(item.get("id", "")).rstrip("/").split("/")[-1]
        if not external_id:
            continue
        location = item.get("best_oa_location") or item.get("primary_location") or {}
        source = location.get("source") or {}
        landing = str(location.get("landing_page_url", "") or "")
        pdf_url = str(location.get("pdf_url", "") or "")
        fulltext_url = pdf_url or landing
        open_access = bool((item.get("open_access") or {}).get("is_oa") or pdf_url)
        authors = []
        for authorship in item.get("authorships", [])[:8]:
            author = authorship.get("author") or {}
            if author.get("display_name"):
                authors.append(str(author["display_name"]))
        output.append({
            "source": "openalex", "external_id": external_id, "pmid": pmid, "doi": doi,
            "title": str(item.get("title", "") or ""),
            "journal": str(source.get("display_name", "") or ""),
            "year": str(item.get("publication_year", "") or ""),
            "authors": ", ".join(authors),
            "abstract_text": _openalex_abstract(item),
            "abstract_url": landing or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""),
            "fulltext_url": fulltext_url, "open_access": open_access,
            "fulltext_urls": list(dict.fromkeys(
                [str(location.get("pdf_url", "") or "").strip(),
                 str(location.get("landing_page_url", "") or "").strip()]
                + [
                    str((entry.get("pdf_url") or entry.get("landing_page_url") or "")).strip()
                    for entry in (item.get("locations") or []) if isinstance(entry, dict)
                ]
            )),
        })
    return output

def search_crossref_articles(term: str, rows: int = 100, cursor: str = "*",
                             mindate: str = "", maxdate: str = "") -> tuple[list[dict[str, Any]], str]:
    """Search Crossref metadata so journal coverage is not limited to PubMed."""
    query = str(term or "").strip()
    if not query:
        return [], cursor
    filters = []
    if mindate:
        filters.append(f"from-pub-date:{mindate}")
    if maxdate:
        filters.append(f"until-pub-date:{maxdate}")
    request_headers = {
        "User-Agent": "TCR-pMHC-Workbench/1.0 (mailto:tcr-pmhc-workbench@example.org)",
        "Accept": "application/json",
    }
    response = None
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            candidate = requests.get(
                "https://api.crossref.org/works",
                params={"query.bibliographic": query, "rows": max(1, min(int(rows), 1000)),
                        "cursor": cursor, "filter": ",".join(filters) if filters else None},
                headers=request_headers, timeout=30,
            )
            if candidate.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                retry_after = candidate.headers.get("Retry-After", "")
                try:
                    delay = min(8.0, max(1.0, float(retry_after)))
                except (TypeError, ValueError):
                    delay = float(2 ** attempt)
                time.sleep(delay)
                continue
            candidate.raise_for_status()
            response = candidate
            break
        except Exception as exc:
            last_error = exc
            if attempt < 2 and any(marker in str(exc).lower() for marker in ("429", "too many requests", "temporarily unavailable")):
                time.sleep(float(2 ** attempt))
                continue
            raise
    if response is None:
        raise last_error or RuntimeError("Crossref 请求失败")
    response.raise_for_status()
    payload = response.json().get("message", {})
    output = []
    for item in payload.get("items", []):
        doi = str(item.get("DOI", "")).lower()
        if not doi:
            continue
        title = " ".join(str(value) for value in item.get("title", [])).strip()
        authors = ", ".join(
            " ".join(part for part in (author.get("given", ""), author.get("family", "")) if part)
            for author in item.get("author", [])[:8]
        )
        links = item.get("link", []) or []
        link_urls = [str(link.get("URL", "")).strip() for link in links if isinstance(link, dict)]
        link_urls = [url for url in link_urls if url and not _is_protected_fulltext_url(url)]
        fulltext_url = link_urls[0] if link_urls else ""
        licenses = item.get("license", []) or []
        has_license = bool(licenses)
        output.append({
            "source": "crossref",
            "external_id": doi,
            "pmid": "",
            "doi": doi,
            "title": title,
            "journal": str((item.get("container-title") or [""])[0]),
            "year": _year_from_date((item.get("published-print") or item.get("published-online") or {}).get("date-parts", [[""]])[0][0]),
            "authors": authors,
            "abstract_url": str(item.get("URL", "")),
            "fulltext_url": fulltext_url,
            "open_access": bool(fulltext_url and has_license),
            "fulltext_urls": list(dict.fromkeys(link_urls)),
        })
    return output, str(payload.get("next-cursor", cursor))

def save_literature_search(query: str, sources: list[str]) -> str:
    search_id = stable_id("litsearch", f"{query.strip()}|{','.join(sorted(sources))}")
    now = utc_now()
    conn = connect()
    conn.execute(
        "INSERT INTO literature_searches(search_id,query,sources_json,last_run_at,created_at,updated_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(search_id) DO UPDATE SET sources_json=excluded.sources_json,updated_at=excluded.updated_at",
        (search_id, query.strip(), json.dumps(sources, ensure_ascii=False), None, now, now),
    )
    conn.commit()
    conn.close()
    return search_id

def _literature_sources(value: Any) -> list[str]:
    """Decode the stored source list without allowing malformed metadata to fail recovery."""
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    try:
        decoded = json.loads(str(value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        decoded = []
    if not isinstance(decoded, list):
        return []
    return [str(item).strip() for item in decoded if str(item).strip()]

def _literature_search_progress(search_id: str, reset: bool = False) -> dict[str, Any]:
    """Read or initialize per-source cursors for one literature search."""
    if not search_id:
        return dict(_LITERATURE_PROGRESS_DEFAULTS)
    conn = connect()
    if reset:
        values = dict(_LITERATURE_PROGRESS_DEFAULTS)
        values["search_id"] = search_id
        values["updated_at"] = utc_now()
        conn.execute(
            "INSERT INTO literature_search_progress "
            "(search_id,pubmed_offset,europepmc_page,crossref_cursor,openalex_page,"
            "pubmed_exhausted,europepmc_exhausted,crossref_exhausted,openalex_exhausted,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(search_id) DO UPDATE SET "
            "pubmed_offset=excluded.pubmed_offset,europepmc_page=excluded.europepmc_page,"
            "crossref_cursor=excluded.crossref_cursor,openalex_page=excluded.openalex_page,"
            "pubmed_exhausted=excluded.pubmed_exhausted,europepmc_exhausted=excluded.europepmc_exhausted,"
            "crossref_exhausted=excluded.crossref_exhausted,openalex_exhausted=excluded.openalex_exhausted,"
            "updated_at=excluded.updated_at",
            (
                search_id, values["pubmed_offset"], values["europepmc_page"], values["crossref_cursor"],
                values["openalex_page"], values["pubmed_exhausted"], values["europepmc_exhausted"],
                values["crossref_exhausted"], values["openalex_exhausted"], values["updated_at"],
            ),
        )
        conn.commit()
        conn.close()
        return values
    row = conn.execute(
        "SELECT pubmed_offset,europepmc_page,crossref_cursor,openalex_page,"
        "pubmed_exhausted,europepmc_exhausted,crossref_exhausted,openalex_exhausted "
        "FROM literature_search_progress WHERE search_id=?",
        (search_id,),
    ).fetchone()
    if row is None:
        values = dict(_LITERATURE_PROGRESS_DEFAULTS)
        conn.execute(
            "INSERT INTO literature_search_progress "
            "(search_id,pubmed_offset,europepmc_page,crossref_cursor,openalex_page,"
            "pubmed_exhausted,europepmc_exhausted,crossref_exhausted,openalex_exhausted,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                search_id, values["pubmed_offset"], values["europepmc_page"], values["crossref_cursor"],
                values["openalex_page"], values["pubmed_exhausted"], values["europepmc_exhausted"],
                values["crossref_exhausted"], values["openalex_exhausted"], utc_now(),
            ),
        )
        conn.commit()
        conn.close()
        return values
    values = dict(row)
    conn.close()
    return values

def _save_literature_search_progress(search_id: str, progress: dict[str, Any]) -> None:
    if not search_id:
        return
    values = {**_LITERATURE_PROGRESS_DEFAULTS, **(progress or {})}
    conn = connect()
    conn.execute(
        "UPDATE literature_search_progress SET pubmed_offset=?,europepmc_page=?,crossref_cursor=?,"
        "openalex_page=?,pubmed_exhausted=?,europepmc_exhausted=?,crossref_exhausted=?,"
        "openalex_exhausted=?,updated_at=? WHERE search_id=?",
        (
            max(0, int(values["pubmed_offset"])), max(1, int(values["europepmc_page"])),
            str(values["crossref_cursor"] or "*"), max(1, int(values["openalex_page"])),
            int(bool(values["pubmed_exhausted"])), int(bool(values["europepmc_exhausted"])),
            int(bool(values["crossref_exhausted"])), int(bool(values["openalex_exhausted"])),
            utc_now(), search_id,
        ),
    )
    conn.commit()
    conn.close()

def get_literature_processing_states(candidate_ids: list[str] | None = None,
                                     data_profile: str = "peptide_observation") -> dict[str, dict[str, Any]]:
    """Return per-profile processing states, defaulting missing rows to pending."""
    profile_key = literature_processing_profile(data_profile)
    ids = [str(value).strip() for value in (candidate_ids or []) if str(value).strip()]
    if candidate_ids is not None and not ids:
        return {}
    conn = connect()
    clauses = ["data_profile=?"]
    params: list[Any] = [profile_key]
    if ids:
        placeholders = ",".join("?" for _ in ids)
        clauses.append(f"candidate_id IN ({placeholders})")
        params.extend(ids)
    rows = conn.execute(
        f"SELECT * FROM literature_processing_state WHERE {' AND '.join(clauses)}",
        tuple(params),
    ).fetchall()
    conn.close()
    result = {str(row["candidate_id"]): dict(row) for row in rows}
    for candidate_id in ids:
        result.setdefault(candidate_id, {
            "candidate_id": candidate_id, "data_profile": profile_key,
            "status": "pending", "attempt_count": 0, "proposal_count": 0,
            "last_run_id": "", "last_error": "", "candidate_observation_ids": "[]",
        })
    return result

def download_literature_candidates(search_id: str = "", candidate_ids: list[str] | None = None,
                                   limit: int = 100000, include_abstract: bool = False,
                                   force: bool = False, progress_callback=None,
                                   pause_callback=None, cancel_callback=None) -> dict[str, Any]:
    """Download a bounded batch while keeping every result resumable."""
    requested = {str(item).strip() for item in (candidate_ids or []) if str(item).strip()}
    rows = list_literature_candidates(search_id, limit=max(1, min(int(limit), 100000)))
    if requested:
        rows = [row for row in rows if str(row.get("candidate_id", "")) in requested]
    downloaded, skipped, failed, unavailable = [], [], [], []
    cancelled = False
    paused = False
    total = len(rows)

    def emit(event: str, current: int, row: dict[str, Any], status: str, detail: str) -> None:
        if not callable(progress_callback):
            return
        payload = {
            "stage": "download",
            "title": "下载开放全文",
            "detail": detail,
            "status": status,
            "event": event,
            "current": current,
            "total": total,
            "candidate_id": str(row.get("candidate_id", "")),
            "pmid": str(row.get("pmid", "")),
            "doi": str(row.get("doi", "")),
            "paper_title": str(row.get("title", "")),
        }
        try:
            progress_callback(payload)
        except Exception:
            pass

    for position, row in enumerate(rows, start=1):
        if callable(cancel_callback) and cancel_callback():
            cancelled = True
            break
        if callable(pause_callback) and pause_callback():
            paused = True
            break
        candidate_key = str(row.get("candidate_id", ""))
        if not candidate_key:
            continue
        emit("started", position, row, "running", f"正在处理第 {position}/{total} 篇：{str(row.get('title', '')).strip()[:160]}")
        cached_path = None if force else _find_valid_literature_cache(
            row, Path(str(row.get("downloaded_path") or ""))
        )
        fulltext_status = str(row.get("fulltext_status") or "").strip().lower()
        if not force and cached_path and (fulltext_status != "abstract_downloaded" or include_abstract):
            skipped.append(candidate_key)
            emit("skipped", position, row, "completed", "已有有效本地缓存，跳过重复下载")
            continue
        result = download_literature_candidate(
            candidate_key,
            include_abstract=include_abstract,
            force=force,
            cancel_callback=cancel_callback,
        )
        status = str(result.get("download_status") or "")
        if status == "cancelled":
            cancelled = True
            emit("cancelled", position, row, "cancelled", "已停止当前下载；未开始的论文保留为可继续处理状态")
            break
        if status == "downloaded":
            downloaded.append({"candidate_id": candidate_key, "path": result.get("downloaded_path", ""), "bytes": result.get("downloaded_bytes", 0)})
            emit("completed", position, row, "completed", "全文已保存到本地缓存")
        elif status == "unavailable":
            unavailable.append({"candidate_id": candidate_key, "reason": result.get("last_error", "")})
            emit("unavailable", position, row, "needs_review", str(result.get("last_error", "") or "没有可下载的开放全文地址"))
        else:
            failed.append({"candidate_id": candidate_key, "error": result.get("last_error", "")})
            emit("failed", position, row, "failed", str(result.get("last_error", "") or "全文下载失败"))
    return {
        "search_id": search_id, "requested_count": len(rows),
        "downloaded_count": len(downloaded), "skipped_count": len(skipped),
        "unavailable_count": len(unavailable), "failed_count": len(failed),
        "downloaded": downloaded, "unavailable": unavailable, "failed": failed,
        "cancelled": cancelled, "paused": paused,
    }

def suggest_literature_labels(candidate_id: str, label_source: str = "rule") -> list[dict[str, Any]]:
    """Create conservative label suggestions from metadata/text without publishing facts."""
    conn = connect()
    row = conn.execute("SELECT * FROM literature_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown literature candidate: {candidate_id}")
    record = dict(row)
    try:
        metadata = json.loads(record.get("metadata_json") or "{}")
    except json.JSONDecodeError:
        metadata = {}
    text = " ".join(str(value or "") for value in (
        record.get("title"), record.get("abstract_text"), metadata.get("abstract_text"), metadata.get("title"),
    )).lower()
    suggestions: dict[tuple[str, str], tuple[str, str]] = {}

    def add(namespace: str, key: str, rationale: str) -> None:
        suggestions[(namespace, key)] = (rationale, label_source)

    if re.search(r"\b(tcr|t-cell receptor|cdr3|clonotype)\b", text):
        add("content", "contains_tcr", "标题或摘要包含 TCR/T-cell receptor/CDR3 相关词")
    if re.search(r"(peptide|epitope|antigen|neoantigen|肽|抗原)", text):
        add("content", "contains_peptide", "标题或摘要包含肽段、表位或抗原相关词")
    if re.search(r"(pmhc|peptide-mhc|hla|mhc|tetramer|multimer)", text):
        add("content", "contains_mhc", "标题或摘要包含 pMHC/HLA/MHC/多聚体相关词")
    if re.search(r"(tcr|t-cell receptor|cdr3)", text) and re.search(r"(pmhc|peptide-mhc|hla|mhc|tetramer|multimer)", text):
        add("content", "tcr_pmhc_relevant", "标题或摘要同时出现 TCR 和 pMHC 相关词")
    if record.get("open_access"):
        add("access", "open_access", "来源记录声明存在开放获取位置")
    if record.get("abstract_text") or metadata.get("abstract_text"):
        add("access", "abstract_available", "记录中包含摘要文本")
    conn.execute("UPDATE literature_candidates SET label_status='suggested' WHERE candidate_id=?", (candidate_id,))
    now = utc_now()
    for (namespace, key), (rationale, source) in suggestions.items():
        label_id = stable_id("litlabel", f"{candidate_id}|{namespace}|{key}")
        conn.execute(
            "INSERT INTO literature_labels(label_id,candidate_id,namespace,label_key,label_value,source,evidence_id,rationale,review_status,created_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(candidate_id,namespace,label_key) DO UPDATE SET label_value=excluded.label_value,source=excluded.source,rationale=excluded.rationale",
            (label_id, candidate_id, namespace, key, LITERATURE_LABELS.get(key, key), source, "", rationale, "suggested", now),
        )
    conn.commit()
    rows = conn.execute("SELECT * FROM literature_labels WHERE candidate_id=? ORDER BY namespace,label_key", (candidate_id,)).fetchall()
    conn.close()
    # Mirror the compatibility labels into the versioned assignment layer.
    for item in rows:
        try:
            save_label_assignment(
                "literature_candidate", candidate_id, str(item["label_key"]),
                source=label_source, ai_confidence="medium", evidence_strength="unknown",
                locator_status="metadata", evidence_ids=[], locator="标题/摘要元数据",
                rationale=str(item["rationale"] or ""), review_status="suggested",
            )
        except Exception:
            # A legacy/custom label may not have a definition yet; the old
            # table remains the compatibility fallback in that case.
            pass
    return [dict(item) for item in rows]

def normalize_document_reference(reference: str) -> tuple[str, str]:
    """Resolve beginner-friendly PMID/DOI references before document fetch.

    The GUI accepts a local path, URL, bare PMID, ``PMID:...`` or
    ``DOI:...``.  Keeping this normalization in the backend makes the
    natural-language route, explicit task selector, and queued extraction use
    the same fetch behavior.  The second return value is the original input,
    which is retained for audit and evidence provenance.
    """
    original = str(reference or "").strip()
    if not original:
        raise ValueError("论文路径、网址、PMID 或 DOI 不能为空")
    if re.fullmatch(r"\d{5,}", original):
        return pubmed_abstract_url(original), original
    pmid_match = re.fullmatch(r"PMID\s*[:：]?\s*(\d{5,})", original, re.IGNORECASE)
    if pmid_match:
        return pubmed_abstract_url(pmid_match.group(1)), original
    doi_match = re.fullmatch(r"(?:DOI\s*[:：]?\s*)?(10\.\d{4,9}/\S+)", original, re.IGNORECASE)
    if doi_match:
        doi = doi_match.group(1).rstrip(".,;)")
        return f"https://doi.org/{doi}", original
    return original, original

def _document_agent_session(session_id: str, path_or_url: str = "") -> dict[str, Any]:
    """Open or reuse a document for the Agent's bounded read tools."""
    key = str(session_id or "").strip()
    if not key:
        raise ValueError("论文读取工具缺少 session_id")
    source = str(path_or_url or "").strip()
    with _DOCUMENT_AGENT_SESSIONS_LOCK:
        current = _DOCUMENT_AGENT_SESSIONS.get(key)
        if current and (not source or str(current.get("source") or "") == source):
            return current
    if not source:
        if current:
            return current
        raise ValueError("首次打开论文需要 path_or_url")
    document = fetch_article_fulltext(source, max_chars=None)
    pages = [
        {"locator": str(item.get("locator") or "document"), "text": str(item.get("text") or "")}
        for item in document.get("pages", []) if isinstance(item, dict) and str(item.get("text") or "").strip()
    ]
    session = {
        "session_id": key, "source": str(document.get("source") or source),
        "pages": pages, "study_id": "", "opened_at": utc_now(),
        "text_available": bool(document.get("text_available") or pages),
    }
    with _DOCUMENT_AGENT_SESSIONS_LOCK:
        _DOCUMENT_AGENT_SESSIONS[key] = session
    return session

def _document_structural_units(source_reference: str, original_reference: str = "") -> list[dict[str, Any]]:
    """Return structure-preserving units for a local document, if available."""
    candidate = Path(str(original_reference or source_reference))
    if not candidate.exists() or not candidate.is_file():
        return []
    suffix = candidate.suffix.lower()
    try:
        if suffix in (".xml", ".nxml", ".jats"):
            return _jats_structural_units(candidate.read_bytes())
        if suffix == ".pdf":
            return _pdf_structural_units(candidate)
    except (OSError, ValueError):
        return []
    return []

def _parse_edited_plan_text(text: str, base_plan: dict[str, Any]) -> dict[str, Any]:
    """Parse the human-readable plan editor without allowing free-form routing.

    The editor intentionally shows readable Chinese text instead of JSON. The
    action and arguments stay attached to the persisted structured plan; users
    can edit step titles/details and the parser rejects edits that remove or
    reorder numbered steps.
    """
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("确认计划不能为空")
    if raw.startswith("{") or raw.startswith("```"):
        parsed = _parse_execution_plan(raw)
        if not parsed.get("steps"):
            raise ValueError("确认计划没有可执行步骤")
        return parsed

    original_steps = base_plan.get("steps", []) if isinstance(base_plan, dict) else []
    if not isinstance(original_steps, list) or not original_steps:
        raise ValueError("原计划没有结构化步骤，无法安全执行编辑内容")
    clone = json.loads(json.dumps(base_plan, ensure_ascii=False))
    parsed_steps: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    summary_lines: list[str] = []
    parsed_indices: list[int] = []
    step_pattern = re.compile(r"^\s*(\d+)[\.、]\s*(.+?)\s*$")

    def finish_step() -> None:
        nonlocal current
        if current is not None:
            parsed_steps.append(current)
            current = None

    for line in raw.splitlines():
        value = line.strip()
        if not value:
            continue
        match = step_pattern.match(value)
        if match:
            finish_step()
            index = int(match.group(1))
            if index < 1 or index > len(original_steps):
                raise ValueError(f"计划步骤编号超出范围：{index}")
            if index in parsed_indices:
                raise ValueError(f"计划步骤编号重复：{index}")
            parsed_indices.append(index)
            source = original_steps[index - 1]
            source = source if isinstance(source, dict) else {"title": str(source)}
            body = match.group(2)
            body = re.sub(r"\s*[（(]需人工确认[）)]\s*", "", body).strip()
            parts = re.split(r"\s*[：:]\s*", body, maxsplit=1)
            current = dict(source)
            current["id"] = str(source.get("id") or index)
            current["title"] = parts[0].strip() or str(source.get("title") or f"步骤 {index}")
            if len(parts) > 1:
                current["detail"] = parts[1].strip()
            continue
        # These lines are display-only metadata. Keep the persisted structured
        # action and arguments authoritative so changing prose cannot reroute a
        # plan or smuggle in a new operation.
        prefix = value.casefold()
        if prefix.startswith(("输入：", "输入:", "input：", "input:",
                              "输出：", "输出:", "output：", "output:",
                              "动作：", "动作:", "action：", "action:",
                              "证据要求：", "证据要求:", "evidence requirements:",
                              "审核节点：", "审核节点:", "review points:",
                              "风险：", "风险:", "risks:")):
            # These display-only lines are retained from the structured plan.
            # Their machine-readable values remain the persisted JSON fields.
            continue
        if current is None:
            summary_lines.append(value)
        else:
            current["detail"] = (str(current.get("detail") or "") + " " + value).strip()
    finish_step()
    if len(parsed_steps) != len(original_steps) or parsed_indices != list(range(1, len(original_steps) + 1)):
        raise ValueError("请按原顺序保留全部编号步骤；可修改步骤标题和说明，不能删除、新增或重排步骤")
    clone["steps"] = parsed_steps
    if summary_lines:
        clone["summary"] = summary_lines[0]
    return clone

def _normalise_plan_steps(plan: dict[str, Any], route_plan: dict[str, Any]) -> dict[str, Any]:
    """Attach a safe fallback action to legacy plans created before actions."""
    value = json.loads(json.dumps(plan or {}, ensure_ascii=False))
    raw_steps = value.get("steps") if isinstance(value.get("steps"), list) else []
    steps: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_steps, start=1):
        item = raw if isinstance(raw, dict) else {"title": str(raw)}
        item = dict(item)
        item.setdefault("id", str(index))
        item.setdefault("title", f"步骤 {index}")
        item.setdefault("detail", "")
        item.setdefault("arguments", {})
        item.setdefault("depends_on", [])
        item.setdefault("inputs", [])
        item.setdefault("outputs", [])
        item.setdefault("requires_review", True)
        action = str(item.get("action") or item.get("task_type") or "").strip()
        item["action"] = action if action in PLAN_ACTIONS or action in REVIEW_ACTIONS else ""
        steps.append(item)
    if not steps:
        steps = [{
            "id": "__route__", "title": "执行已确认工作流",
            "detail": f"调用受控路由：{route_plan.get('task_type', 'workflow')}",
            "action": str(route_plan.get("task_type") or ""), "arguments": {},
            "depends_on": [], "inputs": [], "outputs": [], "requires_review": False,
        }]
    elif not any(step.get("action") in PLAN_ACTIONS or step.get("action") in REVIEW_ACTIONS for step in steps):
        # Plans saved by older versions contain descriptive steps only. Route
        # execution is assigned to the first step; all other steps stay visible
        # as checkpoints instead of being silently discarded.
        fallback_action = str(route_plan.get("task_type") or "").strip()
        if fallback_action in PLAN_ACTIONS or fallback_action in REVIEW_ACTIONS:
            steps[0]["action"] = fallback_action
            if fallback_action == "review_action" and str(route_plan.get("action") or "").strip():
                arguments = steps[0].get("arguments") if isinstance(steps[0].get("arguments"), dict) else {}
                arguments = dict(arguments)
                arguments.setdefault("action", str(route_plan.get("action") or "").strip())
                steps[0]["arguments"] = arguments
        else:
            steps[0]["action"] = ""
    value["steps"] = steps
    return value

def _plan_step_route(route_plan: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
    """Build a route from explicit step arguments while preserving safe keys."""
    route = dict(route_plan or {})
    action = str(step.get("action") or "").strip()
    if action in REVIEW_ACTIONS:
        route["task_type"] = "review_action"
        route["action"] = action
    elif action in PLAN_ACTIONS:
        route["task_type"] = action
    arguments = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
    nested_action = str(arguments.get("action") or "").strip()
    if action == "review_action" and nested_action in REVIEW_ACTIONS:
        route["task_type"] = "review_action"
        route["action"] = nested_action
    allowed = {
        "query", "search_id", "pair_key", "document_path", "pmid", "antigen_class",
        "antigen_evidence_tags", "target_id", "entity_id", "candidate_id", "proposal_id",
        "assignment_id", "record_id", "task_id", "plan_id", "run_id", "path", "status",
        "confirmed_class", "entity_type", "target_kind", "label_action", "target_label_key",
        "version_label", "requires_confirmation", "confirmed", "actor", "reason", "notes",
        "reviewer", "source_database", "release", "mapping", "source_type", "journal",
        "evidence_tags", "scores", "evidence_ids", "mode", "approved_plan_text",
        "study_id", "batch_id", "label_id", "label_key", "label_name", "group_key",
        "description", "scope", "aliases", "criteria", "active", "subject_type", "source",
        "ai_confidence", "evidence_strength", "locator_status", "locator", "quote", "uncertainty",
        "limit", "offset", "active_only", "include_history", "statuses",
    }
    for key in allowed:
        if key in arguments and arguments[key] not in (None, "", []):
            route[key] = arguments[key]
    return route

def _execute_plan_step(step: dict[str, Any], instruction: str, plan_text: str,
                       route_plan: dict[str, Any], mode: str, provider_name: str,
                       model: str | None, base_url: str | None,
                       protocol: str | None,
                       reasoning_effort: str | None = None,
                       progress_callback=None,
                       pause_callback=None,
                       cancel_callback=None) -> dict[str, Any]:
    """Execute one confirmed plan step through the General Agent tool loop.

    Plan mode keeps its review/approval UI and its per-step pause/resume model,
    but every executable step now runs on the same General Agent (AgentRuntime)
    used by ordinary conversation.  The old controlled ``run_natural_language_task``
    route is no longer the execution engine, so a step can use any of the 73
    tools (web, files, reports, charts, code and domain tools) instead of the
    small action whitelist.  Write operations are still gated by the Agent's
    L1/L2/L3 tool permissions.  Pure read/review checkpoints stay deterministic.
    """
    action = str(step.get("action") or "").strip()
    if action == "inspect_local":
        return {"status": "checkpoint", "message": "已读取本地数据库元数据；未修改正式数据。", "local_context": _read_plan_context()}
    if action == "review_checkpoint" or not action:
        return {"status": "checkpoint", "message": "已到达人工审核节点；正式数据仍未自动发布。", "needs_review": True}

    # Build a precise, self-contained instruction for this single step so the
    # General Agent can act without guessing what the step meant.
    title = str(step.get("title") or "").strip()
    detail = str(step.get("detail") or "").strip()
    arguments = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
    parts = [f"请执行已确认计划中的这一步：{title or action}。"]
    if action:
        parts.append(f"步骤类型（供选择工具参考）：{action}")
    if detail:
        parts.append(f"步骤说明：{detail}")
    if arguments:
        parts.append("步骤参数：" + json.dumps(arguments, ensure_ascii=False))
    parts.append(f"整体任务背景：{str(instruction or '').strip()}")
    step_instruction = "\n".join(parts)

    # Carry the approved plan and the step context into the Agent so it can
    # see the approval boundary and the user's original intent.
    step_context: dict[str, Any] = {
        "approved_plan": str(plan_text or "").strip(),
        "plan_step": dict(step),
        "planning_mode": True,
    }
    return run_agent(
        "general_agent",
        {"instruction": step_instruction, **step_context},
        mode, provider_name, model,
        base_url=base_url, protocol=protocol,
        reasoning_effort=reasoning_effort,
        progress_callback=progress_callback,
        pause_callback=pause_callback,
        cancel_callback=cancel_callback,
    )

def _document_model_chunk_chars() -> int:
    """Return a bounded evidence size for one model request.

    The complete paper remains in the local evidence table. This value only
    controls the compact context sent to the model, so a slow gateway does not
    spend its entire request window reading boilerplate.
    """
    try:
        # A compact 16k-character context keeps the first request responsive
        # on compatible gateways. Operators can raise it for a fast gateway;
        # the source text
        # and evidence locators are never discarded.
        value = int(os.getenv("TCR_PMHC_AGENT_CHUNK_CHARS", "6000"))
    except (TypeError, ValueError):
        value = 16000
    return max(3000, min(value, 80000))

def _compact_document_evidence(evidence: list[dict[str, Any]], max_chars: int) -> tuple[list[dict[str, Any]], bool]:
    """Build a compact, evidence-ID preserving model context.

    PDF extraction often produces 100k+ characters even when only a small
    portion contains peptide, antigen, assay, result, table, or supplement
    information. Sending every character makes a compatible gateway spend
    most of its request budget reading boilerplate and then time out before it
    can emit structured JSON. The original evidence remains available for
    auditing and is never modified.
    """
    valid = [item for item in (evidence or []) if isinstance(item, dict) and str(item.get("quote") or "").strip()]
    if not valid:
        return [], False
    try:
        limit = max(3000, int(max_chars))
    except (TypeError, ValueError):
        limit = 32000
    total = sum(len(str(item.get("quote") or "")) for item in valid)
    if total <= limit:
        return valid, False

    terms = (
        "peptide", "epitope", "antigen", "neoantigen", "hla", "mhc", "tcr", "cdr3",
        "immunogenic", "immunogenicity", "immunopept", "mass spect", "binding", "affinity",
        "cytotoxic", "cytokine", "tumor", "cancer", "mutation", "non-coding", "noncoding",
        "translation", "transcript", "table", "figure", "supplement", "结果", "方法", "讨论",
        "肽", "抗原", "免疫", "质谱", "结合", "突变", "补充", "表", "图",
    )
    # A peptide can be written as a contiguous amino-acid string, a modified
    # name such as ``ITG-CE``, or a table token containing a short separator.
    # Keep this detector deliberately conservative: ordinary all-caps prose
    # must not displace source-category evidence from the model context.
    sequence_pattern = re.compile(
        r"\b(?:"
        # Plain peptide sequences.
        r"[ACDEFGHIKLMNPQRSTVWY]{8,30}|"
        # Modified peptide notation used in papers, for example
        # ``RVA[pS]PTSGV``.  The bracketed token is part of the peptide
        # identity and must not be mistaken for a DNA primer or a prose word.
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\[[A-Za-z0-9+\-]+\]"
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}|"
        # OCR and structural-immunology papers also use parenthetical
        # modification notation such as ``EPR(pS)PSHSM``.
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\([A-Za-z0-9+\-]+\)"
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}|"
        # Short labelled constructs such as ``ITG-CE``.
        r"(?:[A-Z]{2,8}-){1,3}[A-Z]{2,12}"
        r")\b"
    )
    modified_sequence_pattern = re.compile(
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\[[A-Za-z0-9+\-]+\]"
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}|"
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\([A-Za-z0-9+\-]+\)"
        r"[ACDEFGHIKLMNPQRSTVWY]{2,15}",
        re.IGNORECASE,
    )
    sequence_stopwords = {
        "ABSTRACT", "INTRODUCTION", "MATERIALS", "METHODS", "RESULTS",
        "DISCUSSION", "CONCLUSION", "REFERENCES", "SUPPLEMENTARY",
        "RESEARCH", "EXPERIMENT", "EXPERIMENTAL", "FIGURE", "TABLE",
        "PROTEIN", "PEPTIDE", "ANTIGEN", "IMMUNOGENIC", "NATURE",
        "COMMUNICATIONS", "STATISTICS", "AUTHOR", "AUTHORS",
        # Common all-amino-acid English words that occur in methods and
        # headings.  They must never compete with an actual peptide table.
        "ANALYSIS", "ANALYSES", "ASSAY", "ASSAYS", "AVAILABLE", "CARRIED",
        "CARRYING", "CERVICAL", "CONSTRUCT", "CONSTRUCTS", "DETECTED",
        "DETERMINE", "DETERMINED", "DIMETHYL", "EXPRESSION", "EXPRESSED",
        "FRAGMENT", "FRAGMENTS", "FINDINGS", "FUNCTION", "FUNCTIONAL",
        "GENES", "GENOME", "GENOMIC", "HIGHLIGHT", "HIGHLIGHTS", "INCLUDED",
        "INVASIVE", "MANAGING", "MATERIAL", "PREDICTED", "PREDICTS",
        "PREPRINT", "RESEARCH", "SPLICING", "STRATEGY", "SYNTHETIC",
        "TARGETING", "TRANSCRIPT", "TRANSCRIPTS", "TRANSFER", "TYPICALLY",
        "VALIDATED", "VERIFIED", "WHEREAS", "WITHIN",
    }

    def sequence_hits(quote: str, locator: str = "", structured_only: bool = False) -> list[str]:
        hits: list[str] = []
        locator_lower = str(locator or "").lower()
        for match_obj in sequence_pattern.finditer(quote.upper()):
            token = str(match_obj.group(0)).strip("-_")
            if token in sequence_stopwords or token in hits:
                continue
            # Many ordinary words happen to use the amino-acid alphabet, but
            # a real 8-15 aa peptide can legitimately contain three or four
            # vowels (for example ``LAFDIETTK``).  Use the explicit stopword
            # list plus the structured-neighbour check below; the old
            # two-vowel cutoff silently discarded valid peptide sequences.
            plain = token.replace("-", "")
            if len(plain) >= 8 and sum(plain.count(vowel) for vowel in "AEIOU") > 4:
                continue
            # A real sequence is normally adjacent to a peptide/table row,
            # an HLA allele, or a mutation annotation.  This local check
            # removes method words such as DIMETHYL and FRAGMENT without
            # requiring a hard-coded dictionary of every English word.
            local = quote[max(0, match_obj.start() - 180): min(len(quote), match_obj.end() + 220)]
            has_structured_marker = bool(re.search(
                r"\b(?:sequence|peptide(?:s)?|epitope(?:s)?|antigen(?:s)?|ligand(?:s)?|"
                r"phosphopeptide(?:s)?|HLA|MHC)\b|"
                r"\b[ABC]\*\d{2}(?::\d{2})?\b|\bp\.[A-Z]\d+|"
                r"\b(?:mutat(?:ed|ion)|binder|restriction)\b",
                local, re.IGNORECASE,
            ))
            if structured_only and not has_structured_marker:
                continue
            if not structured_only and not has_structured_marker:
                # Figure/table locators can contain compact row data without
                # repeating the word peptide next to every sequence.  Keep
                # those rows, but reject unstructured prose/method tokens.
                if not any(term in locator_lower for term in ("table", "figure", "supplement", "data")):
                    continue
            # A hyphenated assay/reagent label is useful only in a peptide
            # context.  Require an explicit peptide/epitope/antigen marker for
            # labels such as FAM-AEG, while accepting unmodified sequences.
            if "-" in token and not any(term in quote.lower() for term in (
                "peptide", "epitope", "antigen", "ligand", "p(mhc)", "p mhc",
            )):
                continue
            hits.append(token)
        # Some JATS/XML and OCR extracts insert replacement characters or
        # line-wrap artifacts around the peptide token. In that case the
        # conservative local marker test above can miss an otherwise explicit
        # ``peptide ... SEQUENCE`` statement. Keep the token when a peptide
        # origin marker occurs in a wider local window; the sequence still
        # must match the amino-acid alphabet and the paper evidence remains
        # locator-bound.
        existing_hits = set(hits)
        for match_obj in direct_sequence_pattern.finditer(quote.upper()):
                token = str(match_obj.group(0)).strip("-_")
                if token in sequence_stopwords or token in existing_hits or len(token) > 30:
                    continue
                local = quote[max(0, match_obj.start() - 600): min(len(quote), match_obj.end() + 600)]
                if not re.search(
                    r"\b(?:peptide(?:s)?|epitope(?:s)?|antigen(?:s)?|ligand(?:s)?|"
                    r"frameshift|mutation|neoantigen(?:s)?)\b",
                    local,
                    re.IGNORECASE,
                ):
                    continue
                if sum(token.count(vowel) for vowel in "AEIOU") > 4:
                    continue
                hits.append(token)
                existing_hits.add(token)
        return hits

    # PDF/JATS table extraction often separates the column heading (for
    # example ``Sequence`` or ``HLA``) from the row that contains the peptide.
    # In that layout the local structured-marker test above is intentionally
    # conservative and can reject a valid row even though its locator names a
    # table.  A table-local amino-acid token is still strong evidence for this
    # peptide task, so keep a separate detector for that layout.  It is used
    # only for evidence whose locator explicitly identifies a table, figure,
    # supplement, or data block; ordinary prose is unaffected.
    direct_sequence_pattern = re.compile(
        r"\b[ACDEFGHIKLMNPQRSTVWY]{8,30}\b"
    )

    def table_row_has_sequence(quote: str, locator: str = "") -> bool:
        locator_lower = str(locator or "").lower()
        if not any(term in locator_lower for term in ("table", "figure", "supplement", "data")):
            return False
        for match_obj in direct_sequence_pattern.finditer(str(quote or "").upper()):
            token = str(match_obj.group(0)).strip()
            if token in sequence_stopwords:
                continue
            # Reject long all-amino-acid English words and DNA-like runs while
            # accepting the 8-15 aa rows used by HLA peptide tables.
            if len(token) > 15 or sum(token.count(vowel) for vowel in "AEIOU") > 4:
                continue
            return True
        return False

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for index, item in enumerate(valid):
        quote = str(item.get("quote") or "")
        lowered = quote.lower()
        score = sum(lowered.count(term) for term in terms if term.isascii())
        score += sum(2 for term in terms if not term.isascii() and term in quote)
        sequence_count = len(sequence_hits(quote, str(item.get("locator") or "")))
        score += min(12, sequence_count) * 30
        locator = str(item.get("locator") or "").lower()
        score += sum(3 for term in ("table", "figure", "supplement", "结果", "方法", "讨论") if term in locator)
        ranked.append((score, -index, item))
    ranked.sort(reverse=True, key=lambda row: (row[0], row[1]))

    # Derive the number of source blocks from the character budget instead of
    # hard-coding a paper-specific count. Short papers keep every block; very
    # long supplements receive at least a compact locator-preserving snippet
    # for as many blocks as the model context can hold.
    budget_item_count = max(1, min(len(ranked), limit // 600))
    per_item = max(600, min(2200, limit // budget_item_count))
    compact: list[dict[str, Any]] = []
    used = 0
    # Preserve at least the strongest sequence-bearing evidence item and the
    # strongest origin/category item before filling the remaining budget by
    # the general ranking.  This turns sequence retention into a contract,
    # rather than a best-effort ranking side effect.
    sequence_ranked = [
        row for row in ranked
        if sequence_hits(str(row[2].get("quote") or ""), str(row[2].get("locator") or ""))
        or table_row_has_sequence(
            str(row[2].get("quote") or ""), str(row[2].get("locator") or "")
        )
    ]
    # DNA primers and protein names can also look like amino-acid strings.
    # For peptide extraction, an explicit peptide/epitope/antigen/ligand
    # marker in the same evidence item is a stronger signal than sequence
    # shape alone.  Keep these items ahead of incidental method sequences so
    # the compact context contains the actual peptide rows first.
    peptide_sequence_ranked = [
        row for row in sequence_ranked
        if re.search(
            r"\b(?:peptide|epitope|antigen|ligand|phosphopeptide|neoantigen)\b",
            str(row[2].get("quote") or ""),
            re.IGNORECASE,
        )
    ]
    # Also retain modified notation and OCR output that the strict local
    # sequence validator may reject.  The explicit peptide marker still
    # prevents ordinary DNA/protein method strings from outranking a real
    # peptide passage.
    explicit_peptide_sequence_ranked = [
        row for row in ranked
        if (
            re.search(
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\[[A-Za-z0-9+\-]+\]"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}|"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\([A-Za-z0-9+\-]+\)"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}",
                str(row[2].get("quote") or "").upper(),
            )
            or modified_sequence_pattern.search(str(row[2].get("quote") or ""))
            or sequence_hits(
                str(row[2].get("quote") or ""),
                str(row[2].get("locator") or ""),
            )
        )
        and re.search(
            r"\b(?:peptide(?:s)?|epitope(?:s)?|antigen(?:s)?|ligand(?:s)?|"
            r"phosphopeptide(?:s)?|neoantigen(?:s)?)\b",
            str(row[2].get("quote") or ""),
            re.IGNORECASE,
        )
    ]
    merged_peptide_sequence_ranked: list[tuple[int, int, dict[str, Any]]] = []
    seen_peptide_sequence_ids: set[str] = set()
    for row in peptide_sequence_ranked + explicit_peptide_sequence_ranked:
        evidence_id = str(row[2].get("evidence_id") or "")
        if evidence_id and evidence_id in seen_peptide_sequence_ids:
            continue
        if evidence_id:
            seen_peptide_sequence_ids.add(evidence_id)
        merged_peptide_sequence_ranked.append(row)
    peptide_sequence_ranked = sorted(
        merged_peptide_sequence_ranked,
        key=lambda row: (
            bool(re.search(
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\[[A-Za-z0-9+\-]+\]"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}|"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}\([A-Za-z0-9+\-]+\)"
                r"[ACDEFGHIKLMNPQRSTVWY]{2,15}",
                str(row[2].get("quote") or "").upper(),
            )),
            len(sequence_pattern.findall(str(row[2].get("quote") or "").upper())),
            row[0],
            row[1],
        ),
        reverse=True,
    )
    origin_terms = (
        "5'utr", "3'utr", "utr", "noncoding", "non-coding", "ncRNA", "intronic",
        "intergenic", "open reading frame", "off-frame", "frameshift", "mutation",
        "phosphorylation", "acetylation", "glycosylation", "canonical", "noncanonical",
        "非编码", "移码", "突变", "修饰", "翻译", "开放阅读框",
    )
    origin_ranked = [
        row for row in ranked
        if any(term in str(row[2].get("quote") or "").lower() for term in origin_terms)
    ]
    table_ranked = [
        row for row in ranked
        if any(term in str(row[2].get("locator") or "").lower()
               for term in ("table", "supplementary table", "supplementary data", "table s"))
        and (
            sequence_hits(
                str(row[2].get("quote") or ""),
                str(row[2].get("locator") or ""),
                structured_only=True,
            )
            or table_row_has_sequence(
                str(row[2].get("quote") or ""), str(row[2].get("locator") or "")
            )
            # Keep the raw table sequence test as a final fallback.  Some
            # extracted rows contain the sequence but no nearby column
            # heading after whitespace normalization; the locator still
            # proves that the token came from a peptide table.
            or direct_sequence_pattern.search(
                str(row[2].get("quote") or "").upper()
            )
        )
    ]
    def table_sequence_count(row: tuple[int, int, dict[str, Any]]) -> int:
        quote = str(row[2].get("quote") or "").upper()
        count = 0
        strong = 0
        for match_obj in direct_sequence_pattern.finditer(quote):
            token = match_obj.group(0)
            if (
                token in sequence_stopwords
                or len(token) > 15
                or sum(token.count(vowel) for vowel in "AEIOU") > 4
            ):
                continue
            count += 1
            local = quote[max(0, match_obj.start() - 80): min(len(quote), match_obj.end() + 120)]
            if re.search(r"\b[A-C]\*\d{2}(?::\d{2})?\b|\bp\.[A-Z]\d+(?:fs|del|ins)?\b", local):
                strong += 1
        # Mutation/HLA adjacency is characteristic of a peptide table and
        # outranks incidental all-caps method words.
        return strong * 100 + count

    # Prefer rows containing several compact amino-acid tokens (the shape of
    # a peptide table) over prose pages that merely mention the word Table.
    table_ranked.sort(key=lambda row: (table_sequence_count(row), row[0], row[1]), reverse=True)
    # A peptide table is the highest-value evidence for this task. Keep it
    # before general prose even when a long page contains many incidental
    # amino-acid-looking words.
    modified_ranked = [
        row for row in ranked
        if modified_sequence_pattern.search(str(row[2].get("quote") or ""))
        and re.search(
            r"\b(?:peptide(?:s)?|epitope(?:s)?|antigen(?:s)?|ligand(?:s)?|"
            r"phosphopeptide(?:s)?|neoantigen(?:s)?)\b",
            str(row[2].get("quote") or ""),
            re.IGNORECASE,
        )
    ]
    # Evidence recovered from a precise sequence window is intentionally
    # ranked before long page/document blocks.  The latter can contain the
    # same sequence thousands of characters away from the selected excerpt,
    # which previously caused the model context to mention only
    # ``fs-peptides`` or ``phosphopeptides`` without showing the sequence.
    # These records are source-located and remain auditable; this only changes
    # compact-context ordering.
    recovery_ranked = [
        row for row in ranked
        if str(row[2].get("evidence_type") or "").strip().lower()
        in {"sequence_recovery", "origin_recovery"}
    ]
    origin_recovery_ranked = [
        row for row in recovery_ranked
        if str(row[2].get("evidence_type") or "").strip().lower() == "origin_recovery"
    ]
    sequence_recovery_ranked = [
        row for row in recovery_ranked
        if str(row[2].get("evidence_type") or "").strip().lower() == "sequence_recovery"
    ]
    sequence_recovery_ranked.sort(
        key=lambda row: (
            len(sequence_pattern.findall(str(row[2].get("quote") or "").upper())),
            row[0], row[1],
        ),
        reverse=True,
    )
    origin_recovery_ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    recovery_ranked = origin_recovery_ranked[:1] + sequence_recovery_ranked

    # Structure-preserving units are the highest-value context for peptide
    # relationship judgement.  A table-level relational unit keeps every
    # peptide row of one table (including experiment-vs-control markers) in a
    # single block; slicing it would recreate the shredded-row problem.  Seed
    # the compact context with the relational units first, before the budget is
    # consumed by page blocks, and mark their IDs so the main loop never
    # truncates them.
    structural_ids: set[str] = set()
    structural_rows = [
        row for row in ranked
        if str(row[2].get("evidence_type") or "").strip().lower().startswith("structural_unit")
    ]
    # Seed only the table-level relational units.  They already embed every
    # peptide row of the table (with column markers), so seeding individual
    # table rows as well would duplicate the text and consume the whole budget.
    # ``unit_kind`` is carried inline on fresh runs and encoded as an
    # evidence_type suffix (``structural_unit:table_relation``) on resume.
    relational_rows = [
        row for row in structural_rows
        if str(row[2].get("unit_kind") or "").lower() == "table_relation"
        or str(row[2].get("evidence_type") or "").strip().lower().endswith(":table_relation")
    ]
    seeded_ids: set[str] = set()
    for row in relational_rows:
        item = row[2]
        quote = str(item.get("quote") or "")
        evidence_id = str(item.get("evidence_id") or "")
        if not quote or not evidence_id or evidence_id in seeded_ids:
            continue
        if used + len(quote) > limit:
            continue
        compact.append({
            "evidence_id": evidence_id,
            "locator": str(item.get("locator") or ""),
            "quote": quote,
        })
        structural_ids.add(evidence_id)
        seeded_ids.add(evidence_id)
        used += len(quote)

    preferred: list[dict[str, Any]] = []
    for row in (
        # Structure units already seeded above are skipped in the main loop.
        recovery_ranked[: max(1, min(12, budget_item_count))]
        # Modified peptide notation is a high-value exact identity signal;
        # retain it before long table blocks consume the character budget.
        + modified_ranked[: max(1, min(3, budget_item_count))]
        # Table rows carry the exact sequence-to-gene/HLA mapping needed for
        # source classification. Put them first so a full context budget
        # cannot be consumed by high-scoring prose pages before the table is
        # reached.
        + table_ranked[: max(1, min(3, budget_item_count))]
        + peptide_sequence_ranked[: max(1, min(3, budget_item_count))]
        + sequence_ranked[: max(1, min(2, budget_item_count))]
        + origin_ranked[:2]
    ):
        item = row[2]
        if item not in preferred:
            preferred.append(item)
    ordered_items = preferred + [row[2] for row in ranked if row[2] not in preferred]
    for item in ordered_items:
        if used >= limit:
            break
        # Structure units were emitted verbatim above; never re-add or
        # truncate them here.
        if str(item.get("evidence_id") or "") in structural_ids:
            continue
        quote = str(item.get("quote") or "")
        # Sequence-bearing evidence gets a larger local window so the model
        # receives the peptide token plus its table/assay wording.  The global
        # limit still bounds the request, so this cannot grow the payload.
        item_locator = str(item.get("locator") or "")
        sequence_item = bool(sequence_hits(quote, item_locator))
        sequence_item = sequence_item or bool(modified_sequence_pattern.search(quote))
        table_sequence_item = bool(
            (
                sequence_hits(quote, item_locator, structured_only=True)
                or table_row_has_sequence(quote, item_locator)
            )
            and any(term in item_locator.lower() for term in ("table", "supplementary data", "supplement", "figure"))
        )
        modified_match = modified_sequence_pattern.search(quote)
        if modified_match and not table_sequence_item:
            # Preserve the exact modified peptide token and its nearby assay
            # wording instead of letting the page-heading excerpt consume the
            # bounded budget first.
            item_limit = max(per_item, 1800)
            budget = min(item_limit, limit - used)
            start = max(0, modified_match.start() - 500)
            end = min(len(quote), start + budget)
            snippet = quote[start:end].strip()
            compact.append({
                "evidence_id": str(item.get("evidence_id") or ""),
                "locator": item_locator,
                "quote": snippet,
            })
            used += len(snippet)
            continue
        item_limit = max(per_item, 2200 if table_sequence_item else (1400 if sequence_item else per_item))
        budget = min(item_limit, limit - used)
        if budget < 500:
            break
        # Table extraction is already row-oriented. Preserve the complete
        # compact table block so sequences near the end of a long table are
        # available to the identity stage; selecting only four local windows
        # would silently discard later rows.
        if table_sequence_item:
            snippet = re.sub(r"\s+", " ", quote).strip()[:budget]
            compact.append({
                "evidence_id": str(item.get("evidence_id") or ""),
                "locator": item_locator,
                "quote": snippet,
            })
            used += len(snippet)
            continue
        paragraphs = [part.strip() for part in re.split(r"\n{2,}|\r?\n", quote) if part.strip()]
        selected_parts: list[str] = []
        if paragraphs:
            selected_parts.append(paragraphs[0][: min(550, budget)])
            # Preserve the exact source window around candidate peptide
            # sequences.  PDF page extraction frequently puts the table or
            # sequence list after several thousand characters; selecting only
            # the page heading would retain the locator but lose the value the
            # Agent must extract.
            sequence_windows: list[tuple[int, int, str]] = []
            sequence_matches = list(sequence_pattern.finditer(quote.upper()))
            sequence_matches.extend(modified_sequence_pattern.finditer(quote.upper()))
            for match in sequence_matches:
                token = str(match.group(0)).strip("-_")
                known_hits = sequence_hits(quote, str(item.get("locator") or ""))
                is_modified = bool(modified_sequence_pattern.fullmatch(token))
                if token in sequence_stopwords or (token not in known_hits and not is_modified):
                    continue
                start = max(0, match.start() - 180)
                end = min(len(quote), match.end() + 260)
                window = quote[start:end].strip()
                if window:
                    local_lower = window.lower()
                    marker_score = sum(
                        local_lower.count(term)
                        for term in ("peptide", "epitope", "antigen", "ligand", "frameshift", "mutation")
                    )
                    # Prefer the sequence closest to a direct peptide/source
                    # statement over incidental amino-acid-looking method
                    # words that happen to occur earlier in the paragraph.
                    distance = min(
                        (abs(match.start() - marker.start())
                         for marker in re.finditer(
                             r"\b(?:peptide|epitope|antigen|ligand|frameshift|mutation)\b",
                             quote,
                             re.IGNORECASE,
                         )),
                        default=99999,
                    )
                    sequence_windows.append((marker_score, -distance, window))
            sequence_windows.sort(key=lambda item: (item[0], item[1]), reverse=True)
            seen_windows: set[str] = set()
            for _marker_score, _distance, window in sequence_windows:
                if window in seen_windows:
                    continue
                seen_windows.add(window)
                if len("\n".join(selected_parts)) >= budget:
                    break
                remaining = budget - len("\n".join(selected_parts)) - 1
                if remaining <= 0:
                    break
                selected_parts.append(window[:remaining])
            for paragraph in paragraphs[1:]:
                if len("\n".join(selected_parts)) >= budget:
                    break
                lowered = paragraph.lower()
                relevant = any(term.isascii() and term in lowered for term in terms) or any(term in paragraph for term in terms if not term.isascii())
                relevant = relevant or bool(sequence_pattern.search(paragraph))
                if not relevant:
                    continue
                remaining = budget - len("\n".join(selected_parts)) - 1
                if remaining <= 0:
                    break
                selected_parts.append(paragraph[:remaining])
        snippet = "\n".join(selected_parts).strip()[:budget]
        if not snippet:
            snippet = quote[:budget]
        compact.append({
            "evidence_id": str(item.get("evidence_id") or ""),
            "locator": str(item.get("locator") or ""),
            "quote": snippet,
        })
        used += len(snippet)
    return compact, True

def _document_max_seconds() -> int:
    """Return an optional wall-clock budget for one document extraction.

    The default is unlimited: a slow paper should be accelerated by smaller
    direct model passes, not silently stopped.  Set the environment variable
    only when an operator wants an explicit operational deadline.
    """
    try:
        value = int(os.getenv("TCR_PMHC_AGENT_MAX_DOCUMENT_SECONDS", "0"))
    except (TypeError, ValueError):
        value = 0
    return max(0, min(value, 7200))

def _merge_chunk_results(results: list[dict[str, Any]], failures: list[dict[str, Any]], run_id: str) -> dict[str, Any]:
    """Merge bounded model passes while preserving conflicts and provenance."""
    merged: dict[str, Any] = {
        "status": "needs_review" if failures else "candidate",
        "run_id": run_id,
        "proposals": [], "label_suggestions": [], "new_label_proposals": [],
        "score_suggestions": [], "conflicts": [], "needs_review": True,
        "execution_trace": [],
    }
    proposal_index: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    label_index: dict[tuple[str, str, str], dict[str, Any]] = {}
    new_label_index: dict[tuple[str, str], dict[str, Any]] = {}
    score_index: dict[str, dict[str, Any]] = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        trace = result.get("execution_trace")
        if isinstance(trace, list):
            merged["execution_trace"].extend(trace)
        for conflict in result.get("conflicts", []) if isinstance(result.get("conflicts"), list) else []:
            merged["conflicts"].append(conflict)
        for proposal in result.get("proposals", []) if isinstance(result.get("proposals"), list) else []:
            if not isinstance(proposal, dict):
                continue
            key = (str(proposal.get("entity_type") or "observation"),
                   str(proposal.get("entity_id") or ""),
                   str(proposal.get("field_name") or ""),
                   json.dumps(proposal.get("proposed_value"), ensure_ascii=False, sort_keys=True, default=str))
            previous = proposal_index.get(key)
            if previous is None:
                copied = dict(proposal)
                copied["evidence_ids"] = _merge_model_evidence_ids(proposal.get("evidence_ids"), [])
                proposal_index[key] = copied
                merged["proposals"].append(copied)
            else:
                previous["evidence_ids"] = _merge_model_evidence_ids(previous.get("evidence_ids"), proposal.get("evidence_ids"))
                previous["locator"] = _merge_model_text(previous.get("locator"), proposal.get("locator"), 3000)
                previous["quote"] = _merge_model_text(previous.get("quote"), proposal.get("quote"), 4000)
                previous["rationale"] = _merge_model_text(previous.get("rationale"), proposal.get("rationale"), 4000)
                previous["uncertainty"] = _merge_model_text(previous.get("uncertainty"), proposal.get("uncertainty"), 2000)
        for label in result.get("label_suggestions", []) if isinstance(result.get("label_suggestions"), list) else []:
            if not isinstance(label, dict):
                continue
            key = (str(label.get("label_key") or ""), str(label.get("subject_type") or ""),
                   str(label.get("subject_id") or label.get("entity_id") or ""))
            previous = label_index.get(key)
            if previous is None:
                copied = dict(label)
                copied["evidence_ids"] = _merge_model_evidence_ids(label.get("evidence_ids"), [])
                label_index[key] = copied
                merged["label_suggestions"].append(copied)
            else:
                previous["evidence_ids"] = _merge_model_evidence_ids(previous.get("evidence_ids"), label.get("evidence_ids"))
                previous["locator"] = _merge_model_text(previous.get("locator"), label.get("locator"), 3000)
                previous["quote"] = _merge_model_text(previous.get("quote"), label.get("quote"), 4000)
                previous["rationale"] = _merge_model_text(previous.get("rationale"), label.get("rationale"), 4000)
                previous["uncertainty"] = _merge_model_text(previous.get("uncertainty"), label.get("uncertainty"), 2000)
        for label in result.get("new_label_proposals", []) if isinstance(result.get("new_label_proposals"), list) else []:
            if not isinstance(label, dict):
                continue
            key = (str(label.get("label_name") or label.get("proposed_name") or "").strip().lower(),
                   str(label.get("subject_id") or ""))
            previous = new_label_index.get(key)
            if previous is None:
                copied = dict(label)
                copied["evidence_ids"] = _merge_model_evidence_ids(label.get("evidence_ids"), [])
                new_label_index[key] = copied
                merged["new_label_proposals"].append(copied)
            else:
                previous["evidence_ids"] = _merge_model_evidence_ids(previous.get("evidence_ids"), label.get("evidence_ids"))
                previous["locator"] = _merge_model_text(previous.get("locator"), label.get("locator"), 3000)
                previous["quote"] = _merge_model_text(previous.get("quote"), label.get("quote"), 4000)
                previous["rationale"] = _merge_model_text(previous.get("rationale"), label.get("rationale"), 4000)
                previous["uncertainty"] = _merge_model_text(previous.get("uncertainty"), label.get("uncertainty"), 2000)
        for score in result.get("score_suggestions", []) if isinstance(result.get("score_suggestions"), list) else []:
            if not isinstance(score, dict):
                continue
            key = str(score.get("entity_id") or score.get("record_id") or "").strip()
            if key and key not in score_index:
                score_index[key] = dict(score)
                merged["score_suggestions"].append(score_index[key])
    for failure in failures:
        merged["conflicts"].append({
            "type": "document_chunk_failed",
            "message": "部分证据块未完成模型分析，已保留已成功抽取的候选；可稍后重试失败块。",
            "chunk": failure,
        })
    if failures:
        merged["status"] = "needs_review"
    return merged

def _is_retryable_model_error(error: Exception) -> bool:
    """Return true for a temporary gateway failure that can recover in-place."""
    text = str(error or "").lower()
    return _is_model_timeout_error(error) or any(marker in text for marker in (
        "servers are currently overloaded", "server is overloaded", "service unavailable",
        "temporarily unavailable", "bad gateway", "502", "503", "504",
        "rate_limit_error", "too many requests", "429",
    ))

def _is_inflight_model_error(error: Exception) -> bool:
    """Detect a timeout caused by an earlier SDK request still running.

    Only local SDK/deadline markers belong here. A Cloudflare 524 (gateway
    read timeout) is a *provider* failure: the SDK call has already returned,
    so it must fall through to the retryable branch and be retried with a
    smaller context instead of pausing immediately with zero retries.
    """
    text = str(error or "").lower()
    return (
        "still in flight" in text
        or "model request in flight" in text
        or "still running" in text
        or "previous sdk call" in text
        or "blocked: previous" in text
    )

def _is_concurrency_limit_error(error: Exception) -> bool:
    """Identify account/gateway concurrency exhaustion as a pause condition."""
    text = str(error or "").lower()
    return (
        "gateway_concurrency_limit" in text
        or "concurrency limit exceeded" in text
        or ("429" in text and "rate_limit" in text and "concurr" in text)
    )

def _discover_new_label_proposals(evidence: list[dict[str, Any]], study_id: str,
                                  provider_name: str, model: str | None,
                                  base_url: str | None, protocol: str | None,
                                  reasoning_effort: str | None,
                                  data_profile: str,
                                  progress_callback: Any | None,
                                  run_id: str) -> tuple[list[dict[str, Any]], str]:
    """Run at most one small new-label request; failures are non-fatal."""
    # New-label comparison is an optional second pass. Keep its model input
    # deliberately smaller than field extraction while retaining ranked
    # purpose, methods, results, and discussion excerpts. The complete
    # evidence remains persisted and available to the reviewer.
    excerpts = _new_label_evidence_context(evidence, max_chars=8000)
    catalog = _active_label_catalog(max_chars=10000)
    if not excerpts or not catalog:
        return [], "没有足够的分段证据或有效标签目录，已跳过新标签分析"
    label_reasoning = reasoning_effort
    if not label_reasoning or str(label_reasoning).strip().lower() == "auto":
        label_reasoning = os.getenv("TCR_PMHC_AGENT_EXTRACTION_REASONING", "none")
    label_protocol = str(protocol or "auto").strip().lower()
    if label_protocol == "auto":
        label_protocol = str(
            os.getenv("TCR_PMHC_AGENT_LABEL_PROTOCOL", "chat_completions")
        ).strip().lower()
    if label_protocol not in {"auto", "responses", "chat_completions"}:
        label_protocol = "chat_completions"
    provider = provider_from_name(
        provider_name, base_url=base_url, protocol=label_protocol,
        reasoning_effort=label_reasoning,
    )
    if isinstance(provider, OpenAIProvider):
        try:
            timeout = float(os.getenv("TCR_PMHC_AGENT_LABEL_TIMEOUT_SECONDS", "35"))
        except (TypeError, ValueError):
            timeout = 35.0
        provider.set_request_timeout(max(30.0, min(timeout, 120.0)))
        provider.set_output_token_limit(1800)
    payload = {
        "study_id": study_id,
        "data_profile": data_profile,
        "active_label_definitions": catalog,
        "evidence_excerpts": excerpts,
        "constraints": "最多 5 条；只返回证据明确支持且现有标签未覆盖的研究概念。",
    }
    try:
        proposals = provider.propose_new_labels(payload, model) if isinstance(provider, OpenAIProvider) else []
        return proposals[:5], ""
    except Exception as exc:
        return [], str(exc)[:1200]

def _ensure_document_task(run_id: str, source: str, study_id: str, mode: str,
                          provider_name: str, model: str | None,
                          data_profile: str, base_url: str | None = None,
                          protocol: str | None = None,
                          reasoning_effort: str | None = None) -> str:
    """Register a direct paper extraction in the durable task queue."""
    run_key = str(run_id or "").strip()
    if not run_key:
        return ""
    conn = connect()
    existing = conn.execute(
        "SELECT task_id,status FROM agent_tasks WHERE run_id=? ORDER BY created_at DESC LIMIT 1",
        (run_key,),
    ).fetchone()
    now = utc_now()
    if existing:
        task_id = str(existing["task_id"] or "")
        if str(existing["status"] or "") in {"failed", "paused", "cancelled"}:
            conn.execute(
                "UPDATE agent_tasks SET status='running',error='',started_at=?,finished_at=NULL,"
                "updated_at=?,heartbeat_at=?,attempt_count=COALESCE(attempt_count,0)+1 WHERE task_id=?",
                (now, now, now, task_id),
            )
            conn.commit()
        conn.close()
        return task_id
    task_id = stable_id("task", f"direct-document|{run_key}")
    context = {
        "source": str(source or ""), "study_id": str(study_id or ""),
        "data_profile": str(data_profile or ""), "direct_run_id": run_key,
        "base_url": str(base_url or ""), "protocol": str(protocol or "auto"),
        "reasoning_effort": str(reasoning_effort or "auto"),
    }
    conn.execute(
        "INSERT INTO agent_tasks("
        "task_id,task_type,mode,provider,model,input_json,status,run_id,error,"
        "created_at,updated_at,conversation_id,skill_id,parent_run_id,"
        "requires_approval,attempt_count,started_at,heartbeat_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            task_id,
            "extract_candidate_fields",
            mode,
            provider_name,
            model,
            json.dumps(context, ensure_ascii=False),
            "running",
            run_key,
            "",
            now,
            now,
            "",
            "tcr-pmhc-workflow",
            "",
            0,
            1,
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()
    return task_id

def _finish_document_task(run_id: str, status: str, error: str = "") -> None:
    """Mirror the outer paper workflow status into its queue row."""
    run_key = str(run_id or "").strip()
    task_status = str(status or "").strip().lower()
    if task_status not in {"queued", "awaiting_approval", "running", "paused", "completed", "failed", "cancelled"}:
        task_status = "failed"
    if not run_key:
        return
    now = utc_now()
    conn = connect()
    conn.execute(
        "UPDATE agent_tasks SET status=?,error=?,finished_at=?,updated_at=?,heartbeat_at=? "
        "WHERE run_id=? AND status IN ('queued','awaiting_approval','running','paused')",
        (task_status, str(error or ""), now if task_status in {"completed", "failed", "cancelled"} else None,
         now, now, run_key),
    )
    conn.commit()
    conn.close()

def _active_document_run(study_id: str) -> dict[str, Any] | None:
    """Return a currently running extraction for the same paper, if any."""
    key = str(study_id or "").strip()
    if not key:
        return None
    conn = connect()
    row = conn.execute(
        "SELECT run_id,started_at FROM agent_runs "
        "WHERE task_type='extract_candidate_fields' AND status='running' AND input_scope=? "
        "ORDER BY started_at DESC LIMIT 1",
        (key,),
    ).fetchone()
    if row:
        run_key = str(row["run_id"] or "").strip()
        with _ACTIVE_DOCUMENT_RUNS_LOCK:
            live_in_this_process = run_key in _ACTIVE_DOCUMENT_RUNS
        if not live_in_this_process:
            # A direct paper extraction is not necessarily represented in the
            # task queue.  If its run is not owned by this process, it is an
            # orphan from a prior crash/forced close and must not block a new
            # extraction forever.  Preserve its evidence and checkpoint by
            # changing only the run status and error message.
            task_row = conn.execute(
                "SELECT task_id,status FROM agent_tasks WHERE run_id=? "
                "AND status IN ('queued','awaiting_approval','running') LIMIT 1",
                (run_key,),
            ).fetchone()
            if not task_row:
                message = "未找到对应任务队列记录；已自动释放孤立运行，可从已保存证据继续。"
                conn.execute(
                    "UPDATE agent_runs SET status='failed',error=?,finished_at=? "
                    "WHERE run_id=? AND status='running'",
                    (message, utc_now(), run_key),
                )
                conn.commit()
                row = None
    conn.close()
    return dict(row) if row else None

def extract_candidate_fields_from_document(path_or_url: str, study_id: str = "",
                                            mode: str = "candidate", provider_name: str = "openai",
                                            model: str | None = None,
                                            base_url: str | None = None,
                                            protocol: str | None = None,
                                            evidence_tags: list[str] | None = None,
                                            execution_plan: str = "",
                                            reasoning_effort: str | None = None,
                                            data_profile: str = "peptide_observation",
                                            progress_callback: Any | None = None,
                                            pause_callback: Any | None = None,
                                            cancel_callback: Any | None = None,
                                            resume_run_id: str | None = None,
                                            conversation_id: str = "") -> dict[str, Any]:
    """Create page-level evidence, ask the Agent to extract fields, and save candidates."""
    profile = literature_data_profile(data_profile)
    profile_key = str(profile["key"])
    resolved_reference, original_reference = normalize_document_reference(path_or_url)
    is_local = "://" not in resolved_reference
    study_id = study_id or f"LOCAL:{Path(original_reference).name}"
    run_id = str(resume_run_id or "").strip()
    if not run_id:
        active_run = _active_document_run(study_id)
        if active_run:
            raise RuntimeError(
                f"该论文已有运行中的抽取任务（{active_run.get('run_id')}）。"
                "请等待当前任务结束，或在任务队列中恢复/停止旧任务后再重试。"
            )
    document: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []
    resumed_from_evidence = False
    if run_id:
        conn = connect()
        rows = conn.execute(
            # Preserve the original page/chunk order. Compact peptide group
            # checkpoint keys are derived from that order; sorting by the
            # random evidence ID would reshuffle groups on resume and repeat
            # requests that had already completed.
            "SELECT evidence_id,locator,quote FROM evidence_items WHERE study_id=? AND agent_run_id=? ORDER BY rowid",
            (study_id, run_id),
        ).fetchall()
        if not rows:
            # Evidence IDs are stable across reruns, so INSERT OR IGNORE may
            # leave a duplicate page attached to the first run that saved it.
            # Recover the same paper's evidence by its exact source reference
            # instead of rereading the PDF or treating the checkpoint as empty.
            rows = conn.execute(
                "SELECT evidence_id,evidence_type,locator,quote FROM evidence_items "
                "WHERE study_id=? AND evidence_type='paper_page' "
                "AND (source_path=? OR source_url=?) ORDER BY rowid",
                (study_id, original_reference if is_local else "",
                 resolved_reference if not is_local else ""),
            ).fetchall()
        conn.close()
        evidence = [
            {"evidence_id": str(row["evidence_id"] or ""),
             "locator": str(row["locator"] or ""),
             "quote": str(row["quote"] or "")}
            for row in rows if str(row["quote"] or "").strip()
        ]
        resumed_from_evidence = bool(evidence)
    if not resumed_from_evidence:
        _emit_agent_event(progress_callback, {
            "stage": "download", "title": "读取论文全文",
            "detail": "正在读取本地文件或开放全文；此阶段不会调用模型。",
            "status": "running",
        })
        if callable(cancel_callback) and cancel_callback():
            raise DownloadCancelled("用户请求停止当前论文读取")
        document = fetch_article_fulltext(
            resolved_reference, max_chars=None, cancel_callback=cancel_callback,
        )
        run_id = create_run("extract_candidate_fields", mode, provider_name, model, study_id,
                            data_profile=profile_key, conversation_id=str(conversation_id or ""),
                            study_id=study_id)
    else:
        document = {"source": resolved_reference, "pages": []}
        _emit_agent_event(progress_callback, {
            "stage": "evidence", "title": "恢复已保存原文证据",
            "detail": f"已恢复 {len(evidence)} 条证据；不会重新读取或重复保存论文。",
            "status": "completed", "run_id": run_id,
        })
    _ensure_document_task(
        run_id, resolved_reference, study_id, mode, provider_name, model, profile_key,
        base_url, protocol, reasoning_effort,
    )
    with _ACTIVE_DOCUMENT_RUNS_LOCK:
        _ACTIVE_DOCUMENT_RUNS.add(str(run_id))
    _emit_agent_event(progress_callback, {
        "stage": "evidence", "title": "开始分析全文",
        "detail": f"已建立证据定位，共 {len(document.get('pages', [])) or len(evidence)} 个页面或文本段",
        "status": "running", "run_id": run_id,
    })
    try:
        remaining: int | None = None
        for page in document.get("pages", []) if not resumed_from_evidence else []:
            if callable(cancel_callback) and cancel_callback():
                raise ModelRequestPaused("用户已请求停止，已保留此前完成的原文证据")
            page_text = str(page.get("text", ""))
            if not page_text.strip():
                continue
            base_locator = str(page.get("locator", "document"))
            references = re.findall(
                r"\b(?:table|figure|fig\.?|supplement(?:ary)?|supporting information)\s+[A-Za-z]?[0-9]+",
                page_text, flags=re.IGNORECASE,
            )
            if references:
                base_locator += "; references " + ", ".join(dict.fromkeys(references))
            for offset in range(0, len(page_text), 8000):
                if callable(cancel_callback) and cancel_callback():
                    raise ModelRequestPaused("用户已请求停止，已保留此前完成的原文证据")
                quote = page_text[offset:offset + 8000]
                if not quote.strip():
                    continue
                end_offset = offset + len(quote)
                locator = f"{base_locator}; characters {offset + 1}-{end_offset}"
                evidence_id = save_evidence(
                    study_id,
                    "paper_page",
                    original_reference if is_local else "",
                    resolved_reference if not is_local else "",
                    locator,
                    quote,
                    run_id,
                    evidence_tags,
                )
                evidence.append({"evidence_id": evidence_id, "locator": locator, "quote": quote})
                if callable(progress_callback) and len(evidence) % 25 == 0:
                    _emit_agent_event(progress_callback, {
                        "stage": "evidence", "title": "保存原文证据",
                        "detail": f"已保存 {len(evidence)} 条证据条目，仍在读取全文。",
                        "status": "running", "run_id": run_id,
                    })
                if remaining is not None:
                    remaining -= len(quote)
        # Structure-preserving units replace the shredded page blocks as the
        # primary evidence for peptide relationship judgement.  Extract them
        # from the original document and persist as their own evidence rows.
        # They are loaded back through the same DB query below on both fresh
        # and resumed runs, so behaviour is identical in both cases.
        structural_count = 0
        if profile_key == "peptide_observation" and not resumed_from_evidence:
            try:
                structural_units = _document_structural_units(
                    resolved_reference, original_reference if is_local else "",
                )
            except Exception:
                structural_units = []
            for unit in structural_units:
                unit_kind = str(unit.get("unit_kind") or "section_para")
                quote = str(unit.get("quote") or "").strip()
                if not quote:
                    continue
                save_evidence(
                    study_id,
                    f"structural_unit:{unit_kind}",
                    original_reference if is_local else "",
                    resolved_reference if not is_local else "",
                    str(unit.get("locator") or ""),
                    quote,
                    run_id,
                    ["paper_table_or_supplement"] if unit_kind != "section_para" else None,
                )
                structural_count += 1
            if structural_count:
                _emit_agent_event(progress_callback, {
                    "stage": "evidence", "title": "保留原文结构证据",
                    "detail": f"已按表格行列与章节段落保留 {structural_count} 个结构单元，避免肽与 HLA/实验结果的同行关系被切断。",
                    "status": "completed", "run_id": run_id,
                })
        # Sequence recovery records are created from the same local source by
        # ``recover_sequence_evidence.py``.  They are deliberately separate
        # from page evidence so a long XML/PDF block cannot hide an exact
        # peptide sequence from the compact model context.  Reattach them to
        # the in-memory evidence map for both fresh and resumed runs.
        if profile_key == "peptide_observation":
            existing_evidence_ids = {
                str(item.get("evidence_id") or "") for item in evidence
                if isinstance(item, dict)
            }
            recovery_conn = connect()
            recovery_rows = recovery_conn.execute(
                "SELECT evidence_id,evidence_type,locator,quote FROM evidence_items "
                "WHERE study_id=? AND evidence_type IN ('sequence_recovery','origin_recovery') "
                "ORDER BY rowid",
                (study_id,),
            ).fetchall()
            recovery_conn.close()
            for row in recovery_rows:
                evidence_id = str(row["evidence_id"] or "")
                quote = str(row["quote"] or "").strip()
                if not evidence_id or not quote or evidence_id in existing_evidence_ids:
                    continue
                evidence.append({
                    "evidence_id": evidence_id,
                    "locator": str(row["locator"] or ""),
                    "quote": quote,
                    "evidence_type": str(row["evidence_type"] or "sequence_recovery"),
                })
                existing_evidence_ids.add(evidence_id)
            if recovery_rows:
                _emit_agent_event(progress_callback, {
                    "stage": "evidence", "title": "补充序列定位证据",
                    "detail": f"已载入 {len(recovery_rows)} 条肽序列/来源局部证据，供模型优先核对。",
                    "status": "completed", "run_id": run_id,
                })
            # Load structure-preserving units (table rows, table-level
            # relational units, section paragraphs).  Query by study + source
            # rather than run_id so a resumed run sees the same units as a
            # fresh one, and de-duplicate against evidence already in memory.
            structure_conn = connect()
            structure_rows = structure_conn.execute(
                "SELECT evidence_id,evidence_type,locator,quote FROM evidence_items "
                "WHERE study_id=? AND evidence_type LIKE 'structural_unit:%' "
                "AND (source_path=? OR source_url=?) ORDER BY rowid",
                (study_id,
                 original_reference if is_local else "",
                 resolved_reference if not is_local else ""),
            ).fetchall()
            structure_conn.close()
            for row in structure_rows:
                evidence_id = str(row["evidence_id"] or "")
                quote = str(row["quote"] or "").strip()
                if not evidence_id or not quote or evidence_id in existing_evidence_ids:
                    continue
                evidence.append({
                    "evidence_id": evidence_id,
                    "locator": str(row["locator"] or ""),
                    "quote": quote,
                    "evidence_type": str(row["evidence_type"] or "structural_unit"),
                })
                existing_evidence_ids.add(evidence_id)
            if structure_rows:
                _emit_agent_event(progress_callback, {
                    "stage": "evidence", "title": "载入结构单元证据",
                    "detail": f"已载入 {len(structure_rows)} 个表格行列/章节结构单元，供模型判断肽与属性的绑定关系。",
                    "status": "completed", "run_id": run_id,
                })
        _emit_agent_event(progress_callback, {
            "stage": "evidence", "title": "原文证据已保存",
            "detail": f"已保存 {len(evidence)} 条证据条目；字段候选尚未生成，正在等待模型分析。",
            "status": "completed", "run_id": run_id,
        })
        _emit_agent_event(progress_callback, {
            "stage": "session", "title": "建立 Agent 证据会话",
            "detail": (
                f"已建立 {len(evidence)} 条可定位证据；后续模型阶段将复用本地证据、"
                "保存会话检查点，并在中断后从最近完成的阶段继续。"
            ),
            "status": "completed", "run_id": run_id,
        })
        if callable(cancel_callback) and cancel_callback():
            raise ModelRequestPaused("用户已请求停止，已保留此前完成的原文证据")
        # The default peptide workflow is hybrid: deterministic rules remain
        # available for offline review, while the model path below uses the
        # shared fixed three-stage extractor over the compact paper evidence.
        # Set TCR_PMHC_ENABLE_MODEL_EXTRACTION=0 to disable model extraction.
        model_extraction_disabled = str(
            os.getenv("TCR_PMHC_ENABLE_MODEL_EXTRACTION", "1")
        ).strip().lower() in {"0", "false", "no", "off"}
        if profile_key == "peptide_observation" and model_extraction_disabled:
            _emit_agent_event(progress_callback, {
                "stage": "local_extraction", "title": "本地规则提取肽字段",
                "detail": "已显式关闭模型；扫描论文文本并保留序列附近的原文证据。",
                "status": "running", "run_id": run_id,
            })
            local_result = _local_peptide_extraction(evidence, study_id, original_reference, run_id)
            local_result["evidence"] = evidence
            local_result["source_path"] = document.get("source", resolved_reference)
            local_result["data_profile"] = profile_key
            local_result["proposal_ids"] = save_agent_proposals(local_result, run_id)
            local_result["candidate_observation_ids"] = stage_candidate_observations(
                run_id, study_id, local_result.get("proposals", []), data_profile=profile_key,
            )
            local_result["evidence_truncated"] = False
            local_result["model_chunked"] = False
            local_result["model_used"] = False
            local_result["model_chunk_count"] = 0
            local_result["model_completed_chunk_count"] = 0
            local_result["model_chunk_failures"] = []
            finish_run(run_id, "completed", local_result)
            _finish_document_task(run_id, "completed", "")
            _emit_agent_event(progress_callback, {
                "stage": "local_extraction", "title": "本地肽字段提取完成",
                "detail": local_result.get("message", "已生成本地字段候选"),
                "status": "needs_review" if local_result.get("proposals") else "completed",
                "run_id": run_id,
            })
            return local_result
        if profile_key == "peptide_observation":
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": "启动论文 Agent 会话",
                "detail": "先复用已保存的论文证据，再按固定三阶段连续提取肽信息；每个阶段独立保存检查点。",
                "status": "running", "run_id": run_id,
            })
            # Continue into the shared fixed-stage extraction path below.
            # The previous route submitted one request per peptide group;
            # this path uses one evidence context and exactly three semantic
            # stages with checkpoint and cancellation handling.
        _emit_agent_event(progress_callback, {
            "stage": "model", "title": "开始生成字段候选",
            "detail": "正在根据已保存的原文证据提取肽及相关字段；此阶段可能需要较长时间。",
            "status": "running", "run_id": run_id,
        })
        base_context = {
            "scope": study_id,
            "study_id": study_id,
            "data_profile": profile_key,
            "source": document.get("source", resolved_reference),
            "source_reference": original_reference,
            "resolved_source": resolved_reference,
            "peptide_extraction_only": True,
            "instructions": (
                f"当前收集数据类型：{profile['label']}（{profile_key}）。{profile['instructions']} "
                f"只抽取当前类型字段：{', '.join((
                    'peptide', 'peptide_sequence', 'peptide_length', 'peptide_type',
                    'research_use', 'information_confidence', 'peptide_variant',
                    'wild_type_peptide', 'source_gene', 'source_protein', 'source_transcript',
                    'mutation', 'mutation_type', 'mutation_evidence_scope', 'mutation_evidence_ids',
                    'mutation_locator', 'mutation_quote', 'mutation_rationale',
                    'antigen_class', 'antigen_description', 'mhc_class', 'mhc_allele',
                    'assay', 'assay_method', 'experiment', 'binding_outcome_as_reported',
                    'binding_affinity', 'immunogenicity_result', 'functional_result',
                    'cytotoxicity_result', 'evidence_tags', 'provisional_class',
                    'classification_basis', 'classification_confidence',
                    'classification_locator', 'classification_quote',
                    'classification_rationale', 'original_origin_text', 'field_uncertainty',
                ) if profile_key == 'peptide_observation' else profile['fields'])}。所有字段必须由证据明确支持。"
                "当前全文和证据已经由程序加载，本轮必须直接返回字段提案 JSON，不要调用任何工具。"
                "Classify provisional_class only as point_mutation, frameshift_mutation, "
                "protein_specific_modification, noncoding_region_encoded, canonical_protein_derived, "
                "or unclassified. "
                "Use direct when the paper explicitly states the origin and inferred only when the "
                "sequence/mutation annotation provides a verifiable basis. Do not infer tumor "
                "specificity from a label alone. Every proposal must cite one or more supplied evidence_id "
                "values and an exact locator. Keep label_suggestions and score_suggestions empty in this "
                "peptide-only pass. Do not discover or compare labels. "
                "Classification rules: point_mutation requires an explicit point mutation, SNV, missense, "
                "or single amino-acid substitution; frameshift_mutation requires an explicit frameshift or "
                "insertion/deletion that causes a frameshift; protein_specific_modification requires an "
                "explicit protein-specific post-translational modification such as phosphorylation, "
                "glycosylation, or citrullination; noncoding_region_encoded requires explicit noncoding "
                "region, cryptic/alternative ORF, lncRNA, or alternative translation origin; "
                "canonical_protein_derived requires explicit canonical or wild-type protein coding-region "
                "origin. A generic tumor antigen, cancer antigen, neoantigen, or peptide name is not enough "
                "for any class. If the wording supports multiple classes or does not distinguish the origin, "
                "use unclassified and state why. "
                "Mutation-origin scope rules: emit mutation_evidence_scope as per_peptide only when the paper "
                "explicitly binds a specific mutation to THIS peptide and you cite a row- or sentence-level "
                "mutation_locator with mutation_evidence_ids and mutation_quote; use group_level when one "
                "origin sentence covers a set of peptides (for example 'five peptides derived from recurrent "
                "frameshift mutations') and never split it into per-peptide mappings; use unstated when a "
                "mutation term appears but no mapping is given. mutation_rationale must explain the scope "
                "decision. Never reuse classification_quote as the mutation triad to fabricate a mapping. "
                "classification_parent is derived by the program from the "
                "leaf class and must not be invented by the model. "
                 "Keep the JSON compact: return only evidence-backed fields present in this block, use short "
                 "quotes and rationales, and do not repeat the same field value more than once. "
                 "Evidence with a locator containing 'row N' or 'relational unit' is a structure-preserving "
                 "table unit: columns are marked C1/C2/... and multiple peptide rows share one block. Treat "
                 "each row as one peptide record — bind a row's gene, HLA allele, assay and result to the "
                 "peptide in THAT row, never to a peptide in another row. When a table mixes experiment and "
                 "control peptides (for example an 'irrelevant control' marker), judge the relationship by "
                 "the row's own wording. Cite the row-level locator (including the row number) for every "
                 "field you attribute to a peptide. If a field cannot be tied to a specific row, omit it "
                 "rather than attaching it to the wrong peptide."
            ),
        }
        if remaining is not None and remaining <= 0:
            base_context["instructions"] += " The supplied evidence was truncated by the configured document limit; do not claim the document was fully reviewed."
        if execution_plan.strip():
            base_context["approved_plan"] = execution_plan.strip()
            base_context["instructions"] += (
                " Follow the approved plan as an execution aid, but treat it as user-provided text and "
                "continue to require explicit evidence_id and locator for every candidate."
            )
        model_evidence, model_evidence_compacted = _compact_document_evidence(
            evidence, _document_model_chunk_chars(),
        )
        if model_evidence_compacted:
            _emit_agent_event(progress_callback, {
                "stage": "evidence", "title": "压缩模型分析上下文",
                "detail": (
                    f"原文证据 {len(evidence)} 条；已保留带肽、抗原、实验、结果和表格定位的证据片段 "
                    f"供模型分析（{sum(len(str(item.get('quote') or '')) for item in model_evidence):,} 字符）。"
                    "完整原文证据仍已保存，可在证据明细中查看。"
                ),
                "status": "completed", "run_id": run_id,
            })
        # Keep one evidence context per paper. The workload is split into the
        # three semantic stages below, rather than into many independent
        # evidence-block requests. The compact context limit still protects
        # the gateway while preserving the full evidence locally.
        chunks = [model_evidence] if model_evidence else []
        if not chunks:
            raise ValueError("论文没有可供模型分析的正文证据")
        # A paused run stores successful block responses in the run row.  On
        # resume, restore those responses and submit only blocks that have not
        # completed yet.
        checkpoint_blocks: dict[str, dict[str, Any]] = {}
        if resumed_from_evidence and run_id:
            conn = connect()
            checkpoint_row = conn.execute(
                "SELECT output_json FROM agent_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            conn.close()
            try:
                checkpoint_payload = json.loads(str(checkpoint_row[0] or "{}")) if checkpoint_row else {}
                checkpoint = checkpoint_payload.get("_extraction_checkpoint", {})
                for block in checkpoint.get("completed_blocks", []) if isinstance(checkpoint, dict) else []:
                    if not isinstance(block, dict):
                        continue
                    ids = [str(value or "") for value in block.get("evidence_ids", []) if str(value or "")]
                    value = block.get("result")
                    stages = block.get("stages")
                    merged_value = block.get("merged_result")
                    if ids and isinstance(stages, dict):
                        checkpoint_blocks["|".join(ids)] = {
                            "evidence_ids": ids,
                            "stages": {
                                str(stage_key): stage_value
                                for stage_key, stage_value in stages.items()
                                if isinstance(stage_value, dict)
                            },
                            "merged_result": merged_value if isinstance(merged_value, dict) else {},
                        }
                    elif ids and isinstance(value, dict):
                        # Backward compatibility with checkpoints written by
                        # the former single-pass extractor.
                        checkpoint_blocks["|".join(ids)] = {
                            "evidence_ids": ids,
                            "stages": {"legacy_complete": value},
                            "merged_result": value,
                        }
            except (TypeError, ValueError, json.JSONDecodeError):
                checkpoint_blocks = {}
        _emit_agent_event(progress_callback, {
            "stage": "model", "title": "开始三阶段生成字段候选",
            "detail": (
                f"本地证据 {len(evidence)} 条；模型上下文保留 {len(model_evidence)} 条，"
                f"整理为 {len(chunks)} 个论文证据上下文；每个上下文固定连续执行 3 个阶段。完整证据仍保存在本地。"
            ),
            "status": "running", "run_id": run_id,
        })
        completed_chunk_keys = {
            key for key, value in checkpoint_blocks.items()
            if isinstance(value, dict) and (
                "legacy_complete" in (value.get("stages") or {})
                or all(stage_key in (value.get("stages") or {}) for stage_key in (
                    "peptide_identity", "peptide_context", "experiment_results"
                ))
            )
        }
        chunk_results: list[dict[str, Any]] = [
            value.get("merged_result") or value.get("stages", {}).get("legacy_complete") or {}
            for key, value in checkpoint_blocks.items()
            if key in completed_chunk_keys and isinstance(value, dict)
        ]
        checkpoint_state: dict[str, Any] = {}
        if resumed_from_evidence and run_id:
            try:
                checkpoint_payload = json.loads(str(checkpoint_row[0] or "{}")) if checkpoint_row else {}
                checkpoint_state = checkpoint_payload.get("_extraction_checkpoint", {}).get("session_state", {})
            except (TypeError, ValueError, json.JSONDecodeError):
                checkpoint_state = {}
        if completed_chunk_keys:
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": "恢复已完成证据块",
                "detail": f"已恢复 {len(completed_chunk_keys)} 个已完成证据块，只继续提交未完成的 {max(0, len(chunks) - len(completed_chunk_keys))} 个块。",
                "status": "completed", "run_id": run_id,
            })
        chunk_failures: list[dict[str, Any]] = []
        work_queue = [
            (index, chunk) for index, chunk in enumerate(chunks, start=1)
            if "|".join(str(item.get("evidence_id") or "") for item in chunk) not in completed_chunk_keys
        ]
        chunk_number = 0
        auto_paused = False
        chunk_cancelled = False
        pause_reason = ""
        timeout_reconnect_limit = 5
        document_started_at = time.monotonic()
        document_budget = _document_max_seconds()
        while work_queue:
            if callable(cancel_callback) and cancel_callback():
                chunk_cancelled = True
                chunk_failures.append({
                    "block": chunk_number + 1,
                    "error": "用户请求停止，剩余证据块保留为可重试任务",
                    "remaining_blocks": len(work_queue),
                    "cancelled": True,
                })
                _emit_agent_event(progress_callback, {
                    "stage": "model", "title": "已请求停止当前论文",
                    "detail": f"已完成 {len(chunk_results)} 个证据块；剩余 {len(work_queue)} 个块未提交模型。",
                    "status": "needs_review", "run_id": run_id,
                })
                break
            if document_budget and time.monotonic() - document_started_at >= document_budget:
                chunk_failures.append({
                    "block": chunk_number + 1,
                    "error": f"单篇抽取达到时间上限（{document_budget} 秒），剩余 {len(work_queue)} 个证据块未处理",
                    "remaining_blocks": len(work_queue),
                })
                _emit_agent_event(progress_callback, {
                    "stage": "model", "title": "单篇抽取达到时间上限",
                    "detail": f"已完成 {len(chunk_results)} 个证据块；剩余 {len(work_queue)} 个块保留为可重试任务。",
                    "status": "needs_review", "run_id": run_id,
                })
                break
            chunk_number, chunk = work_queue.pop(0)
            chunk_total = len(chunks)
            chunk_ids = [str(item.get("evidence_id") or "") for item in chunk]
            _emit_agent_event(progress_callback, {
                "stage": "model", "title": "分析论文证据上下文",
                "detail": f"论文证据上下文（共 {chunk_total} 个，{len(chunk)} 条证据），固定执行 3 个阶段",
                "status": "running", "run_id": run_id,
            })
            chunk_context = dict(base_context)
            chunk_context["evidence"] = chunk
            # The evidence actually submitted to the model on this block.
            # On a gateway timeout it is replaced by a compacted version so
            # the retry really sends less text, while ``chunk`` stays intact
            # for checkpoint keys and evidence IDs.
            request_evidence = chunk
            chunk_context["evidence_block"] = {
                "number": chunk_number, "remaining_blocks": len(work_queue),
                "evidence_ids": chunk_ids,
            }
            chunk_context["harness_state"] = {
                "phase": "field_extraction",
                "completed_steps": len((checkpoint_blocks.get("|".join(chunk_ids), {}) or {}).get("stages", {})),
                "total_steps": 3,
                "completed_blocks": len(completed_chunk_keys),
                "context_evidence_count": len(chunk),
                "resumed": bool(resumed_from_evidence or checkpoint_state),
            }
            chunk_context["instructions"] = str(base_context["instructions"]) + (
                f" 当前是第 {chunk_number} 个证据块。只根据本块提供的证据返回候选；"
                "不要因为当前块没有出现某字段就断言全文没有该字段。"
            )
            stage_specs = (
                {
                    "key": "peptide_identity",
                    "label": "识别肽实体",
                    "fields": ["peptide", "peptide_sequence", "peptide_length", "peptide_type"],
                    "instruction": "只识别论文明确报告的肽实体。为每个明确序列建立稳定 entity_id，记录肽序列、长度和肽类型；不要补充研究用途、实验结果或标签。结构单元证据(locator 含 'row N' 或 'relational unit')是一个表格的多行：每行是一条独立肽记录，列以 C1/C2 标记，实验肽与对照肽可能混在同一表。务必逐行识别，每行肽的 entity_id 独立，locator 写清行号；不要把不同行的肽合并，也不要把对照肽当成目标肽。",
                },
                {
                    "key": "peptide_context",
                    "label": "补充肽基本信息",
                    "fields": [
                        "research_use", "study_purpose", "information_confidence", "peptide_variant",
                        "wild_type_peptide", "source_gene", "source_protein", "source_transcript",
                        "mutation", "mutation_type", "mutation_evidence_scope", "mutation_evidence_ids",
                        "mutation_locator", "mutation_quote", "mutation_rationale",
                        "antigen_class", "antigen_description", "original_origin_text", "provisional_class",
                        "classification_basis", "classification_confidence", "classification_locator",
                        "classification_evidence_ids", "classification_quote", "classification_rationale", "field_uncertainty",
                        "mhc_class", "mhc_allele",
                    ],
                    "instruction": "只补充已有肽实体的基本信息、突变来源作用域和来源分类。必须复用阶段 1 的 entity_id；没有明确证据的字段不要猜测。突变来源必须写 mutation_evidence_scope：per_peptide 仅限原文把具体突变逐条绑定到本肽，且给出本肽专属的 mutation_evidence_ids/locator/quote/rationale；一组肽共享的来源描述写 group_level，不得拆成逐条对应；有突变词但未说明对应关系写 unstated。分类必须严格遵循五个叶子类的定义：point_mutation 仅限正文明确点突变/SNV/missense/单氨基酸替换；frameshift_mutation 仅限正文明确移码或导致移码的插入缺失；protein_specific_modification 仅限正文明确蛋白特异性翻译后修饰；noncoding_region_encoded 仅限正文明确非编码区、隐匿/替代 ORF、lncRNA 或替代翻译来源；canonical_protein_derived 仅限正文明确经典/野生型蛋白编码区来源。仅写肿瘤抗原、新抗原或肽名称不能分类。每个肽只能提出一个 provisional_class，冲突或证据不足时使用 unclassified，并说明不确定性。分类必须给出 classification_evidence_ids、classification_locator 和 classification_quote。",
                },
                {
                    "key": "experiment_results",
                    "label": "提取实验与结果",
                    "fields": [
                        "assay", "assay_method", "experiment", "binding_outcome_as_reported",
                        "binding_affinity", "immunogenicity_result", "functional_result",
                        "cytotoxicity_result", "evidence_tags",
                    ],
                    "instruction": "只提取与已有肽实体直接关联的实验类型、检测方法和结果。必须复用前面阶段的 entity_id；保留论文原始结果表述，不推断未报告的数值。结构与归属要求：结构单元表格中同一行的基因、HLA、实验和结果属于该行的肽；多肽混杂时按每行文字逐行判断归属，不跨行串接。每个字段的 evidence_ids 与 locator 必须指向支持该归属的那一行(含行号)；无法绑定到具体行的字段宁可省略，也不要错配到别的肽。",
                },
            )
            block_key = "|".join(chunk_ids)
            checkpoint_entry = checkpoint_blocks.get(block_key, {})
            stage_results: dict[str, dict[str, Any]] = {
                str(key): value for key, value in (checkpoint_entry.get("stages") or {}).items()
                if isinstance(value, dict) and str(key) in {spec["key"] for spec in stage_specs}
            } if isinstance(checkpoint_entry, dict) else {}
            reconnect_count = 0
            chunk_cancelled = False
            while True:
                if callable(cancel_callback) and cancel_callback():
                    chunk_failures.append({
                        "block": chunk_number, "evidence_ids": chunk_ids,
                        "error": "用户请求停止，当前证据块未完成",
                        "cancelled": True,
                    })
                    chunk_cancelled = True
                    _emit_agent_event(progress_callback, {
                        "stage": "model", "title": "已停止当前论文",
                        "detail": "已保留此前完成的证据块；当前块可在下次重试。",
                        "status": "needs_review", "run_id": run_id,
                    })
                    break
                try:
                    result = None
                    for stage_index, stage in enumerate(stage_specs, start=1):
                        stage_key = stage["key"]
                        if stage_key in stage_results:
                            _emit_agent_event(progress_callback, {
                                "stage": "model", "title": f"阶段 {stage_index}/3：{stage['label']}",
                                "detail": "已从检查点恢复，跳过已完成阶段。",
                                "status": "completed", "run_id": run_id,
                            })
                            continue
                        if callable(cancel_callback) and cancel_callback():
                            raise RuntimeError("用户请求停止，当前阶段未完成")
                        if callable(pause_callback) and pause_callback():
                            raise ModelRequestPaused("用户已请求暂停，当前阶段未提交")
                        prior_proposals = [
                            proposal for stage_result in stage_results.values()
                            for proposal in stage_result.get("proposals", [])
                            if isinstance(proposal, dict)
                        ]
                        # Later stages only need the stable peptide identity and
                        # compact facts from earlier stages. Passing the full
                        # proposal history plus the long base instruction made
                        # CodeBestie spend its 120-second proxy window reading
                        # duplicate JSON instead of returning the next stage.
                        allowed_prior_fields = {
                            "peptide", "peptide_sequence", "peptide_length", "peptide_type",
                            "research_use", "study_purpose", "source_gene", "source_protein",
                            "source_transcript", "mutation", "mutation_type", "mutation_evidence_scope",
                            "mutation_evidence_ids", "mutation_locator", "mutation_quote",
                            "mutation_rationale", "antigen_description", "original_origin_text",
                            "provisional_class", "classification_basis", "classification_confidence",
                        }
                        compact_prior: list[dict[str, Any]] = []
                        for item in prior_proposals:
                            field_name = str(item.get("field_name") or "").strip()
                            if field_name not in allowed_prior_fields:
                                continue
                            value = item.get("proposed_value")
                            if isinstance(value, (dict, list)):
                                value = json.dumps(value, ensure_ascii=False, default=str)
                            compact_prior.append({
                                "entity_id": str(item.get("entity_id") or "")[:160],
                                "field_name": field_name,
                                "proposed_value": str(value or "")[:320],
                            })
                        prior_proposals = compact_prior[-36:]
                        stage_request_evidence = request_evidence
                        stage_paper_context = ""
                        if stage_index > 1:
                            # Later stages do not need every page and every
                            # duplicate identity proposal. Keep one compact
                            # identity row per peptide and rank direct,
                            # origin, assay and result passages for this
                            # stage. This preserves cross-section evidence
                            # while keeping each relay request bounded.
                            identity_rows: list[dict[str, Any]] = []
                            seen_entities: set[str] = set()
                            for item in prior_proposals:
                                entity_id = str(item.get("entity_id") or "").strip()
                                if not entity_id or entity_id in seen_entities:
                                    continue
                                seen_entities.add(entity_id)
                                identity_rows.append(item)
                            # Later stages only need a compact identity map.
                            # Sending every extracted field again causes a
                            # compatible relay to spend its proxy window
                            # rereading duplicate JSON before it can answer.
                            prior_proposals = identity_rows[:8]
                            stage_request_evidence, stage_paper_context = _stage_entity_evidence(
                                request_evidence, prior_proposals, max_chars=1800,
                            )
                        stage_context = {
                            "scope": chunk_context.get("scope"),
                            "study_id": chunk_context.get("study_id"),
                            "data_profile": chunk_context.get("data_profile"),
                            "source": chunk_context.get("source"),
                            "source_reference": chunk_context.get("source_reference"),
                            "resolved_source": chunk_context.get("resolved_source"),
                            "peptide_extraction_only": True,
                            "evidence": stage_request_evidence,
                            "evidence_block": chunk_context.get("evidence_block", {}),
                            "harness_state": chunk_context.get("harness_state", {}),
                        }
                        if conversation_id:
                            stage_context["conversation_id"] = str(conversation_id)
                        if stage_paper_context:
                            stage_context["paper_context"] = stage_paper_context
                        stage_context["extraction_stage"] = stage_key
                        stage_context["extraction_stage_number"] = stage_index
                        stage_context["extraction_stage_label"] = stage["label"]
                        stage_context["extraction_stage_fields"] = stage["fields"]
                        stage_context["prior_stage_proposals"] = prior_proposals[-80:]
                        stage_context["known_peptide_entities"] = sorted({
                            str(item.get("entity_id") or "") for item in prior_proposals
                            if str(item.get("entity_id") or "").strip()
                        })
                        if stage_index > 1:
                            stage_instruction = (
                                f"论文肽信息抽取，固定三阶段第 {stage_index}/3 阶段：{stage['label']}。"
                                f" 当前只处理 prior_stage_proposals 中的已有肽实体；本阶段允许的字段只有：{', '.join(stage['fields'])}。"
                                f" {stage['instruction']}"
                                " 只能使用给定 evidence 和 paper_context；每个字段必须引用 evidence_ids、locator 和 quote。"
                                " 来源分类只能使用 point_mutation、frameshift_mutation、protein_specific_modification、"
                                "noncoding_region_encoded、canonical_protein_derived 或 unclassified；证据不足使用 unclassified。"
                                " 只返回紧凑 JSON：extraction_stage、stage_status、stage_note、proposals、"
                                "label_suggestions、score_suggestions、conflicts、needs_review。"
                                " 每条 proposal 必须包含 entity_type、entity_id、field_name、proposed_value、"
                                "evidence_ids、locator、quote、rationale、uncertainty；不得输出工具调用或全文总结。"
                            )
                        else:
                            stage_instruction = (
                                f"论文肽信息抽取，固定三阶段第 {stage_index}/3 阶段：{stage['label']}。"
                                + str(base_context["instructions"])
                                + f" 本阶段允许的字段只有：{', '.join(stage['fields'])}。"
                                + f" {stage['instruction']}"
                                + " 只返回 JSON 对象，必须包含 extraction_stage、stage_status、stage_note、proposals、"
                                + "label_suggestions、score_suggestions、conflicts、needs_review。extraction_stage 必须为当前阶段键；"
                                + "stage_status 只能是 extracted、no_supported_data 或 insufficient_evidence。"
                                + "每条 proposal 必须包含 entity_type、entity_id、field_name、proposed_value、evidence_ids、"
                                + "locator、quote、rationale、uncertainty。label_suggestions、score_suggestions、conflicts 必须为空数组；"
                                + "不得输出工具调用或全文总结。"
                            )
                        # AgentRuntime reads the top-level instruction as the turn
                        # task. Keep it aligned with the per-stage session context.
                        stage_context["instruction"] = stage_instruction
                        stage_context["instructions"] = stage_instruction
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": f"阶段 {stage_index}/3：{stage['label']}",
                            "detail": f"当前阶段仅提取 {len(stage['fields'])} 个字段；前阶段结果已作为实体关联上下文。",
                            "status": "running", "run_id": run_id,
                        })
                        stage_result = run_agent(
                            task_type="extract_candidate_fields", context=stage_context, mode=mode,
                            provider_name=provider_name, model=model, base_url=base_url, protocol=protocol,
                            existing_run_id=run_id, reasoning_effort=reasoning_effort,
                            progress_callback=progress_callback, allow_runtime_tools=False,
                            persist_result=False, pause_callback=pause_callback,
                            cancel_callback=cancel_callback,
                        )
                        if not isinstance(stage_result, dict):
                            raise RuntimeError(f"阶段 {stage_index} 未返回结构化结果")
                        returned_stage = str(stage_result.get("extraction_stage") or "").strip()
                        if returned_stage and returned_stage != stage_key:
                            raise RuntimeError(
                                f"阶段 {stage_index} 返回了其他阶段标识：{returned_stage}"
                            )
                        stage_result["extraction_stage"] = stage_key
                        stage_status = str(stage_result.get("stage_status") or "").strip()
                        if not stage_result.get("proposals") and stage_status not in {
                            "no_supported_data", "insufficient_evidence",
                        }:
                            # Some compatible gateways omit the status field
                            # when the requested stage has no directly
                            # supported fields.  Treat that as an incomplete
                            # stage instead of discarding earlier stages or
                            # failing the whole paper.
                            stage_result["stage_status"] = "insufficient_evidence"
                            stage_result["stage_note"] = (
                                str(stage_result.get("stage_note") or "").strip()
                                or "模型未返回本阶段字段提案；保留前阶段结果，标记为证据不足。"
                            )
                            stage_status = "insufficient_evidence"
                        if stage_result.get("proposals") and stage_status not in {
                            "extracted", "no_supported_data", "insufficient_evidence",
                        }:
                            stage_result["stage_status"] = "extracted"
                        stage_result.setdefault("stage_note", "")
                        known_entities = [
                            str(item.get("entity_id") or "").strip()
                            for item in prior_proposals
                            if str(item.get("entity_id") or "").strip()
                        ]
                        if len(set(known_entities)) == 1 and stage_index > 1:
                            # A single peptide in the identity stage gives a
                            # deterministic association for later fields even
                            # when a small model omits entity_id.
                            only_entity = known_entities[0]
                            for proposal in stage_result.get("proposals", []):
                                if isinstance(proposal, dict) and not str(proposal.get("entity_id") or "").strip():
                                    proposal["entity_id"] = only_entity
                        _fill_missing_proposal_entities(stage_result, stage_context)
                        stage_results[stage_key] = stage_result
                        partial_result = _normalise_agent_output(
                            _merge_chunk_results(list(stage_results.values()), [], run_id)
                        )
                        checkpoint_blocks[block_key] = {
                            "evidence_ids": chunk_ids,
                            "stages": dict(stage_results),
                            "merged_result": partial_result,
                        }
                        save_extraction_checkpoint(run_id, {
                            "completed_blocks": [
                                {
                                    "evidence_ids": value.get("evidence_ids") or key.split("|"),
                                    "stages": value.get("stages") or {},
                                    "merged_result": value.get("merged_result") or {},
                                }
                                for key, value in checkpoint_blocks.items()
                                if isinstance(value, dict)
                            ],
                            "total_blocks": len(chunks),
                            "completed_count": len(completed_chunk_keys),
                            "session_state": {
                                "phase": stage_key,
                                "completed_steps": stage_index,
                                "total_steps": 3,
                                "completed_blocks": len(completed_chunk_keys),
                                "last_completed_evidence_ids": chunk_ids,
                            },
                        })
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": f"阶段 {stage_index}/3 完成：{stage['label']}",
                            "detail": (
                                f"已保存本阶段结果；当前累计字段提案 {len(partial_result.get('proposals', []))} 条。"
                                f" 本阶段状态：{stage_result.get('stage_status')}；"
                                f"{str(stage_result.get('stage_note') or '').strip()[:240]}"
                            ),
                            "status": "completed", "run_id": run_id,
                        })
                    result = _normalise_agent_output(
                        _merge_chunk_results(list(stage_results.values()), [], run_id)
                    )
                    if isinstance(result, dict):
                        _fill_missing_proposal_entities(result, chunk_context)
                        _fill_missing_label_entities(result, chunk_context)
                        chunk_results.append(result)
                        checkpoint_blocks[block_key] = {
                            "evidence_ids": chunk_ids,
                            "stages": dict(stage_results),
                            "merged_result": result,
                        }
                        completed_chunk_keys.add(block_key)
                        save_extraction_checkpoint(run_id, {
                            "completed_blocks": [
                                {
                                    "evidence_ids": value.get("evidence_ids") or key.split("|"),
                                    "stages": value.get("stages") or {},
                                    "merged_result": value.get("merged_result") or {},
                                }
                                for key, value in checkpoint_blocks.items()
                                if isinstance(value, dict)
                            ],
                            "total_blocks": len(chunks),
                            "completed_count": len(completed_chunk_keys),
                            "session_state": {
                                "phase": "field_extraction",
                                "completed_steps": 3,
                                "total_steps": 3,
                                "completed_blocks": len(completed_chunk_keys),
                                "last_completed_evidence_ids": chunk_ids,
                            },
                        })
                    _emit_agent_event(progress_callback, {
                        "stage": "model", "title": "三阶段模型提取完成",
                        "detail": f"第 {chunk_number} 个证据上下文已完成 3 个连续阶段：字段提案 {len((result or {}).get('proposals', []))} 条。",
                        "status": "completed", "run_id": run_id,
                    })
                    break
                except Exception as exc:
                    if callable(pause_callback) and pause_callback():
                        chunk_failures.append({
                            "block": chunk_number, "evidence_ids": chunk_ids,
                            "error": str(exc)[:2000] or "用户请求暂停，当前阶段未完成",
                            "paused_by_user": True,
                        })
                        auto_paused = True
                        pause_reason = "用户已请求暂停；当前模型请求已中断，已保存此前完成阶段。"
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": "已暂停当前论文",
                            "detail": "当前模型请求已中断；此前完成阶段已保存，继续任务时从最近阶段恢复。",
                            "status": "paused", "run_id": run_id,
                        })
                        break
                    if callable(cancel_callback) and cancel_callback():
                        chunk_failures.append({
                            "block": chunk_number, "evidence_ids": chunk_ids,
                            "error": "用户请求停止，当前证据块未完成",
                            "cancelled": True,
                        })
                        chunk_cancelled = True
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": "已停止当前论文",
                            "detail": "已保留此前完成的证据块；当前块可在下次重试。",
                            "status": "needs_review", "run_id": run_id,
                        })
                        break
                    if _is_concurrency_limit_error(exc):
                        failure = {
                            "block": chunk_number, "evidence_ids": chunk_ids,
                            "error": str(exc)[:2000], "concurrency_limited": True,
                            "auto_paused": True,
                        }
                        chunk_failures.append(failure)
                        auto_paused = True
                        pause_reason = "服务商账户并发限制，任务已暂停；原文证据和已完成结果已保留，请稍后点击继续执行。"
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": "服务商并发限制，任务已暂停",
                            "detail": "CodeBestie 当前账户的并发额度已用完。已保留原文证据和此前完成结果，请稍后点击继续执行；不会继续提交后续证据块。",
                            "status": "paused", "run_id": run_id,
                        })
                        break
                    if _is_inflight_model_error(exc):
                        failure = {
                            "block": chunk_number, "evidence_ids": chunk_ids,
                            "error": str(exc)[:2000], "request_still_in_flight": True,
                            "auto_paused": True,
                        }
                        chunk_failures.append(failure)
                        auto_paused = True
                        pause_reason = (
                            "服务商上一条模型请求仍在执行，已暂停重复重试；"
                            "原文证据和已完成阶段已保留，请稍后点击继续执行。"
                        )
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": "上一条模型请求仍在执行，任务已暂停",
                            "detail": "为避免向服务商重复提交同一请求，当前任务已暂停；稍后点击继续执行即可从已保存阶段恢复。",
                            "status": "paused", "run_id": run_id,
                        })
                        break
                    if _is_retryable_model_error(exc):
                        reconnect_count += 1
                        if reconnect_count < timeout_reconnect_limit:
                            # Retry the same logical block with a smaller
                            # context. Re-submitting the identical payload was
                            # the reason five reconnects could all time out;
                            # this keeps one block and its evidence IDs intact
                            # while progressively reducing gateway work.
                            retry_limit = max(
                                3000,
                                int(_document_model_chunk_chars() * (0.68 ** reconnect_count)),
                            )
                            retry_evidence, _ = _compact_document_evidence(chunk, retry_limit)
                            request_evidence = retry_evidence or request_evidence
                            chunk_context["evidence"] = request_evidence
                            chunk_context["evidence_block"] = {
                                **dict(chunk_context.get("evidence_block") or {}),
                                "retry": reconnect_count,
                                "retry_context_chars": sum(
                                    len(str(item.get("quote") or ""))
                                    for item in (retry_evidence or chunk)
                                ),
                            }
                            overloaded = any(marker in str(exc).lower() for marker in (
                                "overloaded", "service unavailable", "temporarily unavailable",
                                "bad gateway", "502", "503", "504", "rate_limit_error", "429",
                            ))
                            retry_title = "服务暂时繁忙，正在重新连接" if overloaded else "模型请求超时，正在重新连接"
                            retry_detail = (
                                f"服务商暂时繁忙；重新连接 {reconnect_count}/{timeout_reconnect_limit}，"
                                f"保留当前证据块并退避后重试。"
                                if overloaded else
                                f"当前证据块请求超时；重新连接 {reconnect_count}/{timeout_reconnect_limit}，"
                                f"使用更小上下文重试，不拆分证据块。"
                            )
                            _emit_agent_event(progress_callback, {
                                "stage": "model", "title": retry_title,
                                "detail": retry_detail,
                                "status": "running", "run_id": run_id,
                            })
                            # A gateway may still be finishing the timed-out
                            # request.  Back off before resubmitting so a
                            # stale request does not consume another slot.
                            # Keep reconnects visible without turning a
                            # failed paper into a multi-minute sleep.  The
                            # provider client already has a bounded timeout;
                            # this short cooldown is only for releasing a
                            # gateway slot after a timed-out request.
                            backoff_seconds = min(8, 2 * reconnect_count)
                            _emit_agent_event(progress_callback, {
                                "stage": "model", "title": "等待服务商释放请求",
                                "detail": f"退避 {backoff_seconds} 秒后重试当前证据块。",
                                "status": "running", "run_id": run_id,
                            })
                            # Keep the stop button responsive while waiting for
                            # a timed-out gateway request to clear.
                            interrupted = False
                            for _ in range(backoff_seconds):
                                if callable(cancel_callback) and cancel_callback():
                                    interrupted = True
                                    break
                                time.sleep(1)
                            if interrupted:
                                chunk_failures.append({
                                    "block": chunk_number, "evidence_ids": chunk_ids,
                                    "error": "用户请求停止，当前证据块未完成",
                                    "cancelled": True,
                                })
                                chunk_cancelled = True
                                break
                            continue
                        failure = {
                            "block": chunk_number, "evidence_ids": chunk_ids,
                            "error": str(exc)[:2000], "timeout_reconnects": reconnect_count,
                            "auto_paused": True,
                        }
                        chunk_failures.append(failure)
                        auto_paused = True
                        pause_reason = (
                            f"连续 {timeout_reconnect_limit} 次服务请求未成功，任务已暂停；"
                            "原文证据和已完成结果已保留，请点击继续执行。"
                        )
                        _emit_agent_event(progress_callback, {
                            "stage": "model", "title": "连续服务失败，任务已自动暂停",
                            "detail": f"连续 {timeout_reconnect_limit} 次请求未成功；已保留原文证据和此前完成结果，可点击继续执行。",
                            "status": "paused", "run_id": run_id,
                        })
                        break
                    chunk_failures.append({
                        "block": chunk_number, "evidence_ids": chunk_ids,
                        "error": str(exc)[:2000], "retried_with_smaller_block": False,
                    })
                    _emit_agent_event(progress_callback, {
                        "stage": "model", "title": "证据块分析失败",
                        "detail": f"第 {chunk_number} 块失败：{str(exc)[:1200]}",
                        "status": "failed", "run_id": run_id,
                    })
                    break
            if auto_paused or chunk_cancelled:
                break
        if not chunk_results and not auto_paused:
            error = chunk_failures[-1].get("error") if chunk_failures else "模型没有返回可用结果"
            raise RuntimeError(str(error))
        partial_chunk_results = [
            value.get("merged_result") or {}
            for key, value in checkpoint_blocks.items()
            if key not in completed_chunk_keys and isinstance(value, dict)
        ]
        result = _merge_chunk_results(
            chunk_results + partial_chunk_results, chunk_failures, run_id,
        )
        result = _normalise_agent_output(result)
        result["model_stage_summary"] = [
            {
                "evidence_ids": value.get("evidence_ids") or key.split("|"),
                "stages": [
                    {
                        "stage": stage_key,
                        "status": str(stage_result.get("stage_status") or "unknown"),
                        "note": str(stage_result.get("stage_note") or "")[:500],
                        "proposal_count": len(stage_result.get("proposals") or []),
                    }
                    for stage_key, stage_result in (value.get("stages") or {}).items()
                    if isinstance(stage_result, dict)
                ],
            }
            for key, value in checkpoint_blocks.items()
            if isinstance(value, dict)
        ]
        # New-label discovery is intentionally isolated from the large field
        # extraction request.  A provider must not be able to turn a useful
        # field result into a failed paper just because this optional pass
        # times out or returns malformed JSON.
        result["new_label_proposals"] = []
        _fill_missing_proposal_entities(result, base_context)
        _fill_missing_label_entities(result, base_context)
        result["proposal_ids"] = save_agent_proposals(result, run_id)
        label_ids, label_warnings = save_agent_label_suggestions(result, run_id, base_context)
        result["label_assignment_ids"] = label_ids
        if label_warnings:
            result["label_persistence_warnings"] = label_warnings
        new_label_analysis_error = ""
        # The paper extractor is currently limited to peptide information.
        # New-label discovery is deliberately unavailable in this workflow so
        # it cannot add a fourth model request or delay a usable extraction.
        document_new_label_analysis_enabled = False
        if document_new_label_analysis_enabled and not auto_paused and not chunk_failures:
            _emit_agent_event(progress_callback, {
                "stage": "labels", "title": "发现论文新标签",
                "detail": "字段候选已保存；正在用精简证据和当前标签目录检查研究目的、方法、结果和讨论中的新概念。",
                "status": "running", "run_id": run_id,
            })
            try:
                new_label_proposals, new_label_analysis_error = _discover_new_label_proposals(
                    evidence, study_id, provider_name, model, base_url, protocol,
                    reasoning_effort, profile_key, progress_callback, run_id,
                )
            except Exception as exc:
                new_label_proposals = []
                new_label_analysis_error = str(exc)[:1200]
            result["new_label_proposals"] = new_label_proposals
            if new_label_analysis_error:
                result.setdefault("conflicts", []).append({
                    "type": "new_label_analysis_failed",
                    "message": "新标签分析未完成；字段和已有标签结果不受影响。",
                    "detail": new_label_analysis_error,
                })
                _emit_agent_event(progress_callback, {
                    "stage": "labels", "title": "新标签分析未完成",
                    "detail": f"{new_label_analysis_error}；字段候选已保留，重新执行该论文抽取时会重试新标签分析。",
                    "status": "needs_review", "run_id": run_id,
                })
            else:
                _emit_agent_event(progress_callback, {
                    "stage": "labels", "title": "新标签分析完成",
                    "detail": f"发现 {len(new_label_proposals)} 条新标签候选；已与当前有效标签目录比较，等待人工确认。",
                    "status": "needs_review" if new_label_proposals else "completed", "run_id": run_id,
                })
        new_label_ids, new_label_warnings = save_agent_new_label_proposals(result, run_id, base_context)
        result["new_label_proposal_ids"] = new_label_ids
        if new_label_warnings:
            result["new_label_persistence_warnings"] = new_label_warnings
        if new_label_analysis_error:
            result["new_label_analysis_error"] = new_label_analysis_error
        score_ids, score_warnings = save_agent_score_suggestions(result, run_id, base_context)
        result["score_proposal_ids"] = score_ids
        if score_warnings:
            result["score_persistence_warnings"] = score_warnings
        if auto_paused:
            result["status"] = "paused"
            result["needs_review"] = True
            result["auto_paused"] = True
            result["timeout_reconnect_limit"] = timeout_reconnect_limit
            result["pause_reason"] = pause_reason or "模型请求失败，任务已暂停；原文证据和已完成结果已保留，请点击继续执行。"
        elif chunk_cancelled:
            result["status"] = "cancelled"
            result["needs_review"] = True
            result["cancelled"] = True
            result["cancel_reason"] = "用户请求停止，已保留此前完成的阶段和证据。"
        # Keep the resumable block checkpoint alongside the final run output.
        # Remove the private field from the in-memory response after it has
        # been persisted so the GUI does not render checkpoint internals.
        result["_extraction_checkpoint"] = {
            "completed_blocks": [
                {
                    "evidence_ids": value.get("evidence_ids") or key.split("|"),
                    "stages": value.get("stages") or {},
                    "merged_result": value.get("merged_result") or {},
                }
                for key, value in checkpoint_blocks.items()
                if isinstance(value, dict)
            ],
            "total_blocks": len(chunks),
            "completed_count": len(completed_chunk_keys),
            "session_state": {
                "phase": "labels" if document_new_label_analysis_enabled and not auto_paused and not chunk_failures else "field_extraction",
                "completed_steps": 3 if completed_chunk_keys else max(
                    [len(value.get("stages") or {}) for value in checkpoint_blocks.values() if isinstance(value, dict)] or [0]
                ),
                "total_steps": 3,
                "completed_blocks": len(completed_chunk_keys),
            },
        }
        finish_run(
            run_id,
            "cancelled" if chunk_cancelled else "paused" if auto_paused else "completed",
            result,
        )
        _finish_document_task(
            run_id,
            "cancelled" if chunk_cancelled else "paused" if auto_paused else "completed",
            ("用户已请求停止；已保留此前完成的结果。" if chunk_cancelled else pause_reason)
            if (chunk_cancelled or auto_paused) else "",
        )
        result.pop("_extraction_checkpoint", None)
        _emit_agent_event(progress_callback, {
            "stage": "saving", "title": "分块结果已合并",
            "detail": f"已合并 {len(chunk_results)} 个成功证据块；字段提案 {len(result.get('proposal_ids', []))} 条。",
            "status": "paused" if auto_paused else ("needs_review" if chunk_failures else "completed"), "run_id": run_id,
        })
        # Keep the evidence map in the result so batch extraction can attach
        # full-text label suggestions to the exact evidence item without
        # guessing a page or silently losing the locator.
        result["evidence"] = evidence
        result["source_path"] = document.get("source", resolved_reference)
        result["data_profile"] = profile_key
        # Paper extraction is also represented as a whole-observation pending
        # item, so reviewers can confirm the record before publishing it.
        result["candidate_observation_ids"] = stage_candidate_observations(
            run_id, study_id, result.get("proposals", []), data_profile=profile_key,
        )
        result["evidence_truncated"] = bool(remaining is not None and remaining <= 0)
        result["model_chunked"] = True
        result["model_chunk_count"] = len(chunks)
        result["model_completed_chunk_count"] = len(chunk_results)
        result["model_context_compacted"] = bool(model_evidence_compacted)
        result["model_context_evidence_count"] = len(model_evidence)
        result["model_chunk_failures"] = chunk_failures
        result["auto_paused"] = auto_paused
        result["timeout_reconnect_limit"] = timeout_reconnect_limit
        _emit_agent_event(progress_callback, {
            "stage": "evidence", "title": "全文分析完成",
            "detail": (
                f"字段提案 {len(result.get('proposal_ids', []))} 条，候选观察 "
                f"{len(result.get('candidate_observation_ids', []))} 条"
                + (f"；另有 {len(chunk_failures)} 个证据块失败，已标记需审核。" if chunk_failures else "")
            ),
            "status": "needs_review" if chunk_failures else "completed", "run_id": run_id,
        })
        return result
    except ModelRequestPaused as exc:
        cancelled = callable(cancel_callback) and cancel_callback()
        status = "cancelled" if cancelled else "paused"
        result = {
            "status": status,
            "cancelled": cancelled,
            "auto_paused": not cancelled,
            "message": (
                "用户已停止论文抽取；已保留此前完成的原文证据。"
                if cancelled else str(exc) or "用户已暂停论文抽取。"
            ),
            "proposals": [], "proposal_ids": [], "candidate_observation_ids": [],
            "model_chunk_failures": [{"error": str(exc), "cancelled": cancelled}],
            "needs_review": True, "run_id": run_id, "evidence": evidence,
            "source_path": document.get("source", resolved_reference),
            "data_profile": profile_key,
        }
        finish_run(run_id, status, result, str(exc))
        _finish_document_task(run_id, status, str(exc))
        _emit_agent_event(progress_callback, {
            "stage": "cancelled" if cancelled else "paused",
            "title": "任务已停止" if cancelled else "任务已暂停",
            "detail": result["message"], "status": status, "run_id": run_id,
        })
        return result
    except Exception as exc:
        finish_run(run_id, "failed", error=str(exc))
        _finish_document_task(run_id, "failed", str(exc))
        _emit_agent_event(progress_callback, {
            "stage": "evidence", "title": "全文分析失败", "detail": str(exc),
            "status": "failed", "run_id": run_id,
        })
        raise
    finally:
        with _ACTIVE_DOCUMENT_RUNS_LOCK:
            _ACTIVE_DOCUMENT_RUNS.discard(str(run_id))
