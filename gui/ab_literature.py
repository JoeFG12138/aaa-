"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_literature. Import through gui.agent_backend for stability.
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
    from .ab_core import ACTIVE_RECORD_SQL, DATA, DB, MASTER_INDEX_COLUMNS, MASTER_INDEX_DB, PEPTIDE_CLASSIFICATION_PARENT_SYNONYMS, PLAN_ACTIONS, REVIEW_ACTIONS, SCORE_FIELDS, SUPERSEDED_RECORD_STATUS, _PEPTIDE_ORIGIN_MARKERS, _is_plausible_peptide_value, _literature_cache_dir, _log_swallowed, _normalise_peptide_classification, connect, stable_id, utc_now
else:  # pragma: no cover - top-level module import
    from ab_core import ACTIVE_RECORD_SQL, DATA, DB, MASTER_INDEX_COLUMNS, MASTER_INDEX_DB, PEPTIDE_CLASSIFICATION_PARENT_SYNONYMS, PLAN_ACTIONS, REVIEW_ACTIONS, SCORE_FIELDS, SUPERSEDED_RECORD_STATUS, _PEPTIDE_ORIGIN_MARKERS, _is_plausible_peptide_value, _literature_cache_dir, _log_swallowed, _normalise_peptide_classification, connect, stable_id, utc_now

if __package__:
    from .ab_modelio import DownloadCancelled, OpenAIProvider, _candidate_observation_local_row, _candidate_payload_field, _classification_fields, _download_request_with_cancel, _is_access_unavailable_error, _is_http_url, _is_protected_fulltext_url, _is_valid_literature_cache, _iter_xml_elements, _label_assignment_index, _label_filter_matches, _label_relation_matches, _literature_fallback_urls, _mutation_evidence_fields, _new_label_key, _normalise_agent_output, _normalise_extraction_status, _peptide_candidate_key, _peptide_evidence_excerpt, _peptide_origin_agent_material, _peptide_origin_classifier_artifact_dir, _persist_downloaded_evidence, _score_entity_for_record, _tags_match, _xml_child_text, _xml_local_name, list_label_definitions, literature_data_profile, pubmed_abstract_url, save_label_assignment, save_proposal, save_runtime_event, save_score_proposal, update_task_progress
else:  # pragma: no cover - top-level module import
    from ab_modelio import DownloadCancelled, OpenAIProvider, _candidate_observation_local_row, _candidate_payload_field, _classification_fields, _download_request_with_cancel, _is_access_unavailable_error, _is_http_url, _is_protected_fulltext_url, _is_valid_literature_cache, _iter_xml_elements, _label_assignment_index, _label_filter_matches, _label_relation_matches, _literature_fallback_urls, _mutation_evidence_fields, _new_label_key, _normalise_agent_output, _normalise_extraction_status, _peptide_candidate_key, _peptide_evidence_excerpt, _peptide_origin_agent_material, _peptide_origin_classifier_artifact_dir, _persist_downloaded_evidence, _score_entity_for_record, _tags_match, _xml_child_text, _xml_local_name, list_label_definitions, literature_data_profile, pubmed_abstract_url, save_label_assignment, save_proposal, save_runtime_event, save_score_proposal, update_task_progress

def is_literature_search_request(text: str) -> bool:
    """Recognize broad external-literature requests before model routing."""
    value = re.sub(r"\s+", "", str(text or "").lower())
    search_markers = ("检索", "搜索", "查找", "查文献", "查论文", "网上检索", "在线检索", "找", "找文献", "找论文", "收集", "发现", "挖掘", "search", "find", "discover", "literature")
    topic_markers = ("tcr", "t-cell", "pmhc", "p-mhc", "mhc", "hla", "肿瘤", "新抗原", "抗原", "文献", "论文", "文章", "literature", "paper", "publication", "article")
    generic = any(marker in value for marker in search_markers) and (
        any(marker in value for marker in topic_markers)
        or value in {"网上检索", "在线检索", "检索", "online search", "onlinesearch"}
    )
    if generic:
        return True
    # A hard count plus an explicit literature noun is an unambiguous request
    # even without a search verb, e.g. "给我十二篇相关的文章" / "20 papers".
    literature_nouns = ("文献", "论文", "文章", "paper", "article", "publication", "study")
    if extract_requested_paper_count(text) > 0 and any(noun in value for noun in literature_nouns):
        return True
    return False

def extract_requested_paper_count(text: str) -> int:
    """Extract an explicit number of papers from a user request.

    Returns 0 when the request carries no count, so callers can keep their
    existing broad default instead of silently turning "找文献" into "一篇".
    Covers Chinese numerals (including compound forms like 十二/二十/一百二十),
    Arabic digits, and English forms (2 papers, one article, a single study).
    """
    value = str(text or "").strip()
    if not value:
        return 0

    def _cn_number(token: str) -> int:
        if token == "单":
            return 1
        digits = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                  "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        total = 0
        section = 0
        current = 0
        for char in token:
            if char in digits:
                current = digits[char]
            elif char == "十":
                section += (current or 1) * 10
                current = 0
            elif char == "百":
                section += (current or 1) * 100
                current = 0
            else:
                return 0
        return total + section + current

    chinese = re.search(r"([零一二两三四五六七八九十百]+|单)\s*(?:篇|份|个|条|项)(?:文献|论文|文章)?", value)
    if chinese:
        number = _cn_number(chinese.group(1))
        if 1 <= number <= 1000:
            return number
        return 0
    digit = re.search(r"(\d{1,4})\s*(?:篇|份|个|条|项)(?:文献|论文|文章)?", value)
    if digit:
        number = int(digit.group(1))
        return number if 1 <= number <= 1000 else 0
    noun = r"(?:papers?|articles?|stud(?:y|ies))"
    english_digit = re.search(rf"\b(\d{{1,4}})\s+{noun}\b", value, re.IGNORECASE)
    if english_digit:
        number = int(english_digit.group(1))
        return number if 1 <= number <= 1000 else 0
    en_words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "eleven": 11, "twelve": 12, "twenty": 20, "thirty": 30,
        "a": 1, "an": 1, "single": 1,
    }
    english_word = re.search(rf"\b({ '|'.join(en_words) })\s+{noun}\b", value, re.IGNORECASE)
    if english_word:
        return en_words[english_word.group(1).lower()]
    return 0

def _review_status_from_text(value: str, default: str = "approved") -> str:
    """Map common Chinese/English review wording to the stored status key."""
    compact = re.sub(r"\s+", "", str(value or "").lower())
    if any(token in compact for token in ("拒绝", "驳回", "reject", "rejected", "deny")):
        return "rejected"
    if any(token in compact for token in ("需修改", "需要修改", "退回修改", "revision", "needs_revision")):
        return "needs_revision"
    if any(token in compact for token in ("待审核", "待确认", "pending", "suggested")):
        return "pending"
    if any(token in compact for token in ("撤销", "supersede", "移除")):
        return "superseded"
    if any(token in compact for token in ("确认", "通过", "批准", "同意", "approve", "approved", "confirm")):
        return "approved"
    return default

def _review_target_id(raw: str) -> str:
    """Extract an explicit record/proposal/task/plan identifier from a command."""
    text = str(raw or "")
    # Accept the field-style identifiers emitted by the GUI and commonly used
    # in copied table rows (candidate_id=..., proposal_id:..., etc.).  The
    # older parser only matched the bare word ``candidate`` and therefore
    # missed the actual identifier when ``_id`` was present.
    named = re.search(
        r"(?:candidate|observation|proposal|field|score|label(?:_assignment|_proposal)?|"
        r"import(?:_record)?|record|pair|plan|task|run)_?id\s*[:：=#]?\s*"
        r"([A-Za-z0-9_.:-]{5,})",
        text, flags=re.IGNORECASE,
    )
    if named:
        return str(named.group(1)).strip("`'\"，,。；;")
    explicit = re.search(
        r"(?:id|编号|记录号|记录编号|候选编号|任务编号|计划编号|提案编号|assignment|proposal|candidate|task|plan)"
        r"\s*[:：=#]?\s*([A-Za-z][A-Za-z0-9_.:-]{4,}|\d{5,})",
        text, flags=re.IGNORECASE,
    )
    if explicit:
        return str(explicit.group(1)).strip("`'\"，,。；;")
    prefixed = re.search(
        r"\b((?:cand(?:idate)?|prop(?:osal)?|field|score|label(?:_assignment|proposal)?|"
        r"import(?:_record)?|record|obs(?:ervation)?|pair|plan|task|run)[_-][A-Za-z0-9_-]{4,})\b",
        text, flags=re.IGNORECASE,
    )
    return str(prefixed.group(1)).strip() if prefixed else ""

def _review_path(raw: str, suffixes: tuple[str, ...] = ("csv", "tsv", "xlsx", "pdf", "txt")) -> str:
    """Extract a quoted or Windows path while preserving spaces in filenames."""
    suffix = "|".join(re.escape(item) for item in suffixes)
    quoted = re.search(r"[\"“]([^\"”]+?\.(?:" + suffix + r"))[\"”]", str(raw or ""), re.IGNORECASE)
    if quoted:
        return quoted.group(1).strip()
    drive = re.search(r"([A-Za-z]:[\\/][^\r\n,，；;]+?\.(?:" + suffix + r"))(?=$|\s|[，；;,])", str(raw or ""), re.IGNORECASE)
    if drive:
        return drive.group(1).strip()
    relative = re.search(
        r"(?:文件|路径|path|file|from|到|至)\s*[:：=]?\s*"
        r"([.]{0,2}[\\/][^\r\n,，；;\s]+\.(?:" + suffix + r")|"
        r"[A-Za-z0-9_.-]+\.(?:" + suffix + r"))(?=$|\s|[，；;,])",
        str(raw or ""), flags=re.IGNORECASE,
    )
    if relative:
        return relative.group(1).strip()
    bare = re.search(
        r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]+\.(?:" + suffix + r"))(?=$|\s|[，；;,])",
        str(raw or ""), flags=re.IGNORECASE,
    )
    if bare:
        return bare.group(1).strip()
    return ""

def _review_output_path(raw: str) -> str:
    """Extract an export directory or file path, including paths without a suffix."""
    text = str(raw or "")
    quoted = re.search(r"[\"“]([^\"”]+)[\"”]", text)
    if quoted:
        value = quoted.group(1).strip()
        if value:
            return value
    drive = re.search(
        r"([A-Za-z]:[\\/][^\r\n,，；;]*?)(?=\s+(?:version|版本)\b|$|[，；;,])",
        text, flags=re.IGNORECASE,
    )
    if drive:
        return drive.group(1).strip()
    relative = re.search(
        r"(?:到|至|路径|path|to)\s*[:：=]?\s*([.]{0,2}[\\/][^\r\n,，；;\s]+|output[\\/][^\r\n,，；;\s]+)",
        text, flags=re.IGNORECASE,
    )
    if relative:
        return relative.group(1).strip()
    bare = re.search(r"(?<![A-Za-z0-9_.-])(output[\\/][^\r\n,，；;\s]+)", text, flags=re.IGNORECASE)
    return bare.group(1).strip() if bare else ""

def _review_route_from_text(instruction: str, session_context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Parse deterministic database operations into one audited route.

    The parser intentionally requires an explicit target for mutations.  It
    never turns a vague phrase such as ``发布`` into a database-wide write.
    """
    raw = str(instruction or "").strip()
    compact = re.sub(r"\s+", "", raw.lower())
    if not compact:
        return None
    target_id = _review_target_id(raw)
    if not target_id and isinstance(session_context, dict):
        # Follow-up commands such as “确认这一条” may safely reuse an
        # explicitly stored target from the immediately preceding UI result.
        for key in ("target_id", "entity_id", "candidate_id", "proposal_id",
                    "assignment_id", "record_id", "task_id", "plan_id", "run_id"):
            candidate = str(session_context.get(key) or "").strip()
            if candidate:
                target_id = candidate
                break
    path = _review_path(raw)
    output_path = _review_output_path(raw)
    pair_match = re.search(r"pair(?:[_ -]?key)?\s*[:：=#]?\s*([A-Za-z0-9_-]{5,})", raw, re.IGNORECASE)
    pair_key = pair_match.group(1).strip() if pair_match else ""
    if not pair_key and re.search(r"pair[_-]", raw, re.IGNORECASE):
        pair_key = target_id if target_id.lower().startswith("pair") else ""
    if not pair_key:
        pair_key = str((session_context or {}).get("pair_key") or "").strip()
    actor_match = re.search(r"(?:操作者|审核人|actor|reviewer)\s*[:：=]\s*([^，,;；\s]+)", raw, re.IGNORECASE)
    actor = actor_match.group(1).strip() if actor_match else "gui_user"
    reason_match = re.search(r"(?:原因|备注|理由|reason|note)\s*[:：=]\s*(.+)$", raw, re.IGNORECASE)
    reason = reason_match.group(1).strip() if reason_match else raw
    confirmed = any(token in compact for token in (
        "确认发布", "确定发布", "确认回滚", "确定回滚", "确认执行", "确定执行",
        "确认导出", "确定导出", "确认全部发布", "确定全部发布", "确认发布全部", "确定发布全部",
        "确认运行", "确定运行", "confirmpublish", "confirmrollback", "confirmexecute",
        "publishconfirmed", "rollbackconfirmed", "executeconfirmed", "confirmexport",
        "确认新增标签", "确认保存标签", "确认启用标签", "确认停用标签", "确认标签赋值",
        "confirmsavelabel", "confirmtogglelabel", "confirmlabelassignment",
    ))
    base = {
        "task_type": "review_action", "action": "", "query": raw,
        "target_id": target_id, "entity_id": target_id, "pair_key": pair_key,
        "path": path, "status": _review_status_from_text(raw), "actor": actor,
        "reason": reason, "requires_confirmation": False, "confirmed": confirmed,
        "target_kind": "imported_record" if any(token in compact for token in ("导入记录", "导入行", "imported_record", "importrecord")) else "observation",
        "version_label": "", "confirmed_class": "", "label_action": "",
        "label_id": "", "label_key": "", "label_name": "", "group_key": "custom",
        "description": "", "scope": "peptide", "aliases": [], "criteria": {},
        "active": True, "subject_type": "peptide", "source": "human",
        "ai_confidence": "medium", "evidence_strength": "unknown", "locator_status": "missing",
        "evidence_ids": [], "locator": "", "quote": "", "uncertainty": "",
        "entity_type": "score" if any(token in compact for token in ("评分", "score")) else "observation",
        "target_label_key": "", "rationale": "识别为受控数据操作请求", "needs_review": True,
    }

    def route(action: str, **updates: Any) -> dict[str, Any]:
        result = dict(base)
        result["action"] = action
        result.update(updates)
        if action in {"publish_import", "publish_candidate_observation", "publish_field_proposal",
                       "publish_score", "publish_all_reviews", "export_database_release",
                       "rollback", "execute_plan", "save_label_definition", "toggle_label_definition",
                       "save_label_assignment"} and not result.get("confirmed"):
            result["requires_confirmation"] = True
        return result

    # File import and export are checked before generic review wording.
    if path and any(path.lower().endswith("." + ext) for ext in ("csv", "tsv", "xlsx")):
        if any(token in compact for token in ("预览", "preview", "查看映射", "字段映射")):
            return route("preview_import")
        if any(token in compact for token in ("导入", "import")):
            return route("import_file")
    if any(token in compact for token in ("导出审计", "导出运行记录", "exportaudit", "auditreport")):
        return route("export_audit_report", path=path or output_path or str((session_context or {}).get("export_path") or "output/agent_audit"))
    if any(token in compact for token in (
        "导出正式库", "导出正式数据库", "发布版本", "exportrelease",
        "exportdatabaserelease", "exportdatabase", "database_release",
    )):
        version_match = re.search(r"(?:版本|version)\s*[:：=]?\s*([A-Za-z0-9_.-]+)", raw, re.IGNORECASE)
        return route("export_database_release", path=path or output_path or str((session_context or {}).get("export_path") or "output"), version_label=version_match.group(1) if version_match else "")
    if any(token in compact for token in ("回滚", "rollback", "撤回发布")):
        return route("rollback", entity_type=("score" if any(token in compact for token in ("评分", "score")) else "observation"))

    if any(token in compact for token in ("合并证据", "合并相同数据", "mergeevidence", "mergepair")):
        return route("merge_pair_evidence", target_id=target_id, entity_id=target_id)

    # New-label review must precede generic label-assignment review.
    if any(token in compact for token in ("新增标签", "保存标签定义", "修改标签定义", "新建标签", "savelabel", "createlabel")):
        key_match = re.search(r"(?:标签键|label(?:_key)?|key)\s*[:：=]?\s*([A-Za-z][A-Za-z0-9_-]{2,})", raw, re.IGNORECASE)
        name_match = re.search(r"(?:标签名称|名称|label(?:_name)?|name)\s*[:：=]\s*([^，,；;]+)", raw, re.IGNORECASE)
        group_match = re.search(r"(?:分组|group)\s*[:：=]\s*([A-Za-z][A-Za-z0-9_-]*)", raw, re.IGNORECASE)
        scope_match = re.search(r"(?:适用对象|对象|scope)\s*[:：=]\s*(peptide|paper|both|肽|论文|两者)", raw, re.IGNORECASE)
        alias_match = re.search(r"(?:同义词|别名|aliases?)\s*[:：=]\s*([^；;]+)", raw, re.IGNORECASE)
        scope = (scope_match.group(1).strip().lower() if scope_match else "peptide")
        scope = {"肽": "peptide", "论文": "paper", "两者": "both"}.get(scope, scope)
        aliases = [item.strip() for item in re.split(r"[,，、]", alias_match.group(1)) if item.strip()] if alias_match else []
        return route(
            "save_label_definition", label_key=key_match.group(1).strip() if key_match else "",
            label_name=name_match.group(1).strip() if name_match else "",
            group_key=group_match.group(1).strip() if group_match else "custom",
            scope=scope, aliases=aliases,
        )
    if any(token in compact for token in ("停用标签", "启用标签", "恢复标签", "禁用标签", "togglelabel")):
        active = not any(token in compact for token in ("停用", "禁用", "disable", "deactivate"))
        return route("toggle_label_definition", label_id=target_id, target_id=target_id, active=active)
    if any(token in compact for token in ("给肽添加标签", "给观察添加标签", "保存标签赋值", "添加标签赋值", "savelabelassignment")):
        label_match = re.search(r"(?:标签|label)\s*[:：=]?\s*([A-Za-z][A-Za-z0-9_-]{2,})", raw, re.IGNORECASE)
        subject_match = re.search(r"(?:肽|观察|subject|candidate|observation)\s*(?:id|编号)?\s*[:：=]?\s*([A-Za-z][A-Za-z0-9_.:-]{4,})", raw, re.IGNORECASE)
        return route(
            "save_label_assignment", target_id=subject_match.group(1).strip() if subject_match else target_id,
            entity_id=subject_match.group(1).strip() if subject_match else target_id,
            label_key=label_match.group(1).strip() if label_match else "",
            subject_type="peptide" if any(token in compact for token in ("肽", "peptide")) else "observation",
        )
    if any(token in compact for token in ("新标签", "标签提案", "labelproposal", "newlabel")):
        label_action = "reject" if _review_status_from_text(raw) == "rejected" else (
            "merge_existing" if any(token in compact for token in ("合并", "并入", "merge")) else "accept_new"
        )
        label_target = re.search(r"(?:并入|合并到|merge(?:_existing)?\s*(?:into|to)?)\s*[:：=]?\s*([A-Za-z][A-Za-z0-9_-]{3,})", raw, re.IGNORECASE)
        return route("review_new_label", label_action=label_action, target_label_key=label_target.group(1) if label_target else "")
    if any(token in compact for token in ("标签赋值", "审核标签", "确认标签", "拒绝标签", "labelassignment", "reviewlabel")):
        return route("review_label_assignment")

    if any(token in compact for token in ("分类确认", "确认分类", "修改分类", "confirmclassification", "classification")) and any(token in compact for token in ("候选", "观察", "peptide", "肽", "candidate_id", "observation_id", "candidate_", "obs_")):
        class_token = (
            r"point_mutation|frameshift_mutation|protein_specific_modification|"
            r"noncoding_region_encoded|canonical_protein_derived|unclassified|"
            r"点突变|移码突变|蛋白质特异性翻译后修饰|非编码区编码|经典蛋白编码区来源|未分类"
        )
        class_match = re.search(
            r"(?:分类|class(?:ification)?)(?:\s*(?:[:：=]|is|为|to)\s*|\s+)"
            r"(" + class_token + r")\b",
            raw, re.IGNORECASE,
        )
        return route("confirm_candidate_classification", confirmed_class=class_match.group(1) if class_match else "")
    if any(token in compact for token in ("发布候选观察", "发布论文观察", "publishcandidateobservation", "publishcandidate")):
        return route("publish_candidate_observation")
    if any(token in compact for token in (
        "审核候选观察", "确认候选观察", "拒绝候选观察", "候选观察审核",
        "reviewcandidateobservation", "reviewcandidate", "approvecandidateobservation",
        "confirmcandidateobservation", "rejectcandidateobservation",
    )):
        return route("review_candidate_observation")
    if any(token in compact for token in ("发布字段", "发布字段提案", "publishfield", "publishproposal")):
        return route("publish_field_proposal")
    if any(token in compact for token in ("批准字段", "确认字段", "审核字段提案", "approvefield", "approveproposal")):
        return route("approve_field_proposal")
    if any(token in compact for token in ("发布评分", "publishscore")):
        return route("publish_score")
    if any(token in compact for token in ("批准评分", "确认评分", "审核评分", "approvescore")):
        return route("approve_score")

    if any(token in compact for token in ("暂停计划", "pauseplan")):
        return route("pause_plan")
    if any(token in compact for token in ("恢复计划", "resumeplan")):
        return route("resume_plan")
    if any(token in compact for token in ("取消计划", "cancelplan")):
        return route("cancel_plan")
    if any(token in compact for token in ("执行计划", "运行计划", "executeplan", "runplan")):
        return route("execute_plan")
    if any(token in compact for token in ("批准任务", "确认任务", "approvetask")):
        return route("approve_task")
    if any(token in compact for token in ("运行任务", "执行任务", "重试任务", "runtask", "retrytask")):
        return route("run_task")
    if any(token in compact for token in ("暂停任务", "pausetask")):
        return route("pause_task")
    if any(token in compact for token in ("恢复任务", "resumetask")):
        return route("resume_task")
    if any(token in compact for token in ("取消任务", "cancel task", "canceltask")):
        return route("cancel_task")

    if any(token in compact for token in ("全部确认", "确认全部审核", "approveall", "approveallreviews")):
        return route("approve_all_reviews")
    if any(token in compact for token in ("全部发布", "发布全部已确认", "publishall", "publishallreviews")):
        return route("publish_all_reviews")

    if any(token in compact for token in ("审核导入", "确认导入", "拒绝导入", "reviewimport", "importreview")):
        return route("review_import")
    if any(token in compact for token in ("发布导入", "发布导入记录", "publishimport")):
        return route("publish_import")
    return None

def _normalise_antigen_class(value: Any, description: Any = "") -> str:
    """Map explicit class labels or wording to one controlled origin class."""
    v1_class = _normalise_peptide_classification(value, description)
    if v1_class:
        return v1_class
    raw = " ".join(str(item or "") for item in (value if isinstance(value, list) else [value, description])).strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            raw = " ".join(str(item or "") for item in parsed)
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    lowered = raw.lower()
    parent_matches = [
        parent for parent, aliases in PEPTIDE_CLASSIFICATION_PARENT_SYNONYMS.items()
        if any(alias.lower() in lowered for alias in aliases)
    ]
    if len(parent_matches) == 1:
        return parent_matches[0]
    # Keep old broad English keys readable as parent nodes. Specific leaf
    # wording was handled above by the five-leaf normalizer.
    if "mutation_derived" in lowered or "mutation-derived" in lowered:
        return "gene_mutation_derived"
    if "noncoding_derived" in lowered:
        return "noncoding_region_encoded"
    if "post_translationally_modified" in lowered:
        return "protein_specific_modification"
    return ""

def _normalise_antigen_evidence_tags(value: Any, description: Any = "") -> list[str]:
    """Extract explicit tumor-antigen evidence descriptors as review metadata."""
    raw = " ".join(str(item or "") for item in (value if isinstance(value, list) else [value, description])).strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            raw = " ".join(str(item or "") for item in parsed)
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    lowered = raw.lower()
    markers = {
        "explicit_tumor_antigen_claim": ("explicit_tumor_antigen_claim", "tumor antigen", "tumour antigen", "cancer antigen", "肿瘤抗原", "癌抗原"),
        "tumor_restricted_expression": ("tumor_restricted_expression", "tumor-specific", "tumour-specific", "tumor restricted", "tumour restricted", "肿瘤特异", "肿瘤限制", "tumor tissue", "肿瘤组织"),
        "normal_tissue_exclusion": ("normal_tissue_exclusion", "absent from normal", "not expressed in normal", "normal tissue negative", "正常组织不表达", "正常组织阴性", "排除正常组织"),
        "tumor_immunogenicity": ("tumor_immunogenicity", "immunogenic", "t-cell response", "t cell response", "immune response", "免疫原性", "t细胞反应", "t 细胞反应"),
    }
    return [tag for tag, values in markers.items() if any(marker in lowered for marker in values)]

def create_run(task_type: str, mode: str, provider: str, model: str | None,
               input_scope: str, prompt_version: str = "tcr-pmhc-workflow-v1",
               data_profile: str = "", conversation_id: str = "",
               skill_id: str = "tcr_pmhc_workflow", parent_run_id: str = "",
               phase: str = "intent", requires_approval: bool = False,
               study_id: str = "") -> str:
    run_id = stable_id("run", f"{task_type}|{mode}|{input_scope}|{time.time_ns()}")
    conn = connect()
    conn.execute(
        "INSERT INTO agent_runs(run_id,task_type,mode,provider,model,prompt_version,input_scope,status,started_at,data_profile,conversation_id,skill_id,parent_run_id,phase,tool_round,requires_approval,study_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, task_type, mode, provider, model, prompt_version, input_scope, "running", utc_now(), data_profile,
         conversation_id, skill_id, parent_run_id, phase, 0, int(bool(requires_approval)), str(study_id or "")),
    )
    conn.commit()
    conn.close()
    return run_id

def finish_run(run_id: str, status: str, output: Any = None, error: str | None = None) -> None:
    conn = connect()
    # Keep private resumability metadata when the public result is finalized.
    # A pause or provider failure may arrive immediately after a transcript or
    # extraction checkpoint was written; replacing output_json wholesale would
    # make the next "continue" start from an empty Agent session.
    existing_payload: dict[str, Any] = {}
    try:
        row = conn.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
        parsed = json.loads(str(row[0] or "{}")) if row else {}
        if isinstance(parsed, dict):
            existing_payload = parsed
    except (TypeError, ValueError, json.JSONDecodeError):
        existing_payload = {}
    if isinstance(output, dict):
        final_payload = dict(output)
        for key, value in existing_payload.items():
            if str(key).startswith("_") and key not in final_payload:
                final_payload[key] = value
        output = final_payload
    elif output is None and existing_payload:
        output = existing_payload
    conn.execute(
        "UPDATE agent_runs SET status=?, output_json=?, error=?, finished_at=? WHERE run_id=?",
        (status, json.dumps(output, ensure_ascii=False) if output is not None else None, error, utc_now(), run_id),
    )
    conn.commit()
    conn.close()

def load_agent_session_checkpoint(run_id: str) -> dict[str, Any]:
    """Load the durable Agent message checkpoint for a resumable session."""
    key = str(run_id or "").strip()
    if not key:
        return {}
    conn = connect()
    row = conn.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (key,)).fetchone()
    conn.close()
    try:
        payload = json.loads(str(row[0] or "{}")) if row else {}
        value = payload.get("_agent_session_checkpoint", {})
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}

def _emit_agent_event(progress_callback, event: dict[str, Any] | None) -> None:
    """Send a small, safe audit event to the UI without exposing hidden CoT."""
    if not isinstance(event, dict):
        return
    payload = dict(event)
    ephemeral = bool(payload.get("_ephemeral"))
    payload.setdefault("timestamp", utc_now())
    status = str(payload.get("status") or "running").strip().lower()
    stage = str(payload.get("stage") or "status").strip().lower()
    event_name = str(payload.get("event_type") or payload.get("type") or "progress").strip().lower()
    if stage == "tool" or event_name in {"tool_call", "tool_result", "function_call"}:
        payload.setdefault("item_kind", "tool_call")
    elif event_name in {"model_output_delta", "text_delta", "assistant_stream"}:
        payload.setdefault("item_kind", "assistant_stream")
    elif stage in {"model", "model_request", "model_response", "reasoning"}:
        payload.setdefault("item_kind", "model_step")
    elif stage in {"completed", "failed", "paused", "cancelled"}:
        payload.setdefault("item_kind", "turn_state")
    else:
        payload.setdefault("item_kind", "status")
    payload.setdefault(
        "lifecycle",
        "started" if status == "running" else
        "finished" if status in {"completed", "failed", "paused", "cancelled", "needs_review"}
        else "updated",
    )
    payload.setdefault("phase", "final_answer" if stage == "final_answer" else "commentary")
    run_id = str(payload.get("run_id") or "").strip()
    if run_id and not ephemeral:
        try:
            event_id = save_runtime_event(run_id, payload)
            payload.setdefault("event_id", event_id)
            payload.setdefault("item_id", event_id)
        except Exception as exc:
            _log_swallowed(f"_emit_agent_event: save_runtime_event failed for run {run_id}", exc)
        # Single-paper extraction is represented in the task queue as well as
        # in agent_runs. Inner Runtime events must update its live stage, but
        # only the outer paper workflow may mark the task completed.
        try:
            conn = connect()
            task_row = conn.execute(
                "SELECT task_id FROM agent_tasks WHERE run_id=? "
                "AND status IN ('queued','awaiting_approval','running','paused') "
                "ORDER BY created_at DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            conn.close()
            if task_row and not ephemeral:
                event_status = str(payload.get("status") or "").strip().lower()
                queue_status = event_status if event_status in {"running", "paused", "failed", "cancelled"} else None
                update_task_progress(str(task_row[0]), payload, status=queue_status)
        except Exception:
            pass
    if not callable(progress_callback):
        return
    try:
        progress_callback(payload)
    except Exception:
        # UI callbacks must never make a data-processing task fail.
        return

def save_plan_steps(plan_id: str, plan: dict[str, Any]) -> list[str]:
    """Persist the structured steps belonging to a plan.

    Steps are stored separately so a plan can be resumed and inspected without
    reparsing the model's display text. This function is idempotent for the
    same plan and step index.
    """
    if not plan_id:
        return []
    raw_steps = plan.get("steps", []) if isinstance(plan, dict) else []
    if not isinstance(raw_steps, list):
        raw_steps = []
    conn = connect()
    now = utc_now()
    step_ids: list[str] = []
    # A structured JSON edit may legitimately replace the step list with a
    # shorter, still-valid plan. Remove obsolete persisted rows first so a
    # later resume cannot execute steps that are no longer in the approved
    # plan. The human-readable editor normally preserves all rows, but this
    # boundary also protects recovery scripts and future integrations.
    conn.execute(
        "DELETE FROM agent_plan_steps WHERE plan_id=? AND step_index>?",
        (plan_id, len(raw_steps)),
    )
    for index, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            raw = {"title": str(raw)}
        step_key = str(raw.get("id") or index)
        step_id = stable_id("plan_step", f"{plan_id}|{index}|{step_key}")
        title = str(raw.get("title") or raw.get("name") or f"步骤 {index}").strip()
        detail = str(raw.get("detail") or raw.get("description") or "").strip()
        action = str(raw.get("action") or raw.get("task_type") or "").strip()
        if action not in PLAN_ACTIONS and action not in REVIEW_ACTIONS:
            action = ""
        arguments = raw.get("arguments") if isinstance(raw.get("arguments"), dict) else {}
        depends_on = raw.get("depends_on") if isinstance(raw.get("depends_on"), list) else []
        inputs = raw.get("inputs") if isinstance(raw.get("inputs"), list) else []
        outputs = raw.get("outputs") if isinstance(raw.get("outputs"), list) else []
        requires_review = 1 if bool(raw.get("requires_review", True)) else 0
        conn.execute(
            """INSERT INTO agent_plan_steps
            (step_id,plan_id,step_index,step_key,title,detail,action,arguments_json,
             depends_on_json,inputs_json,outputs_json,requires_review,status,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(plan_id,step_index) DO UPDATE SET
                step_key=excluded.step_key,title=excluded.title,detail=excluded.detail,
                action=excluded.action,arguments_json=excluded.arguments_json,
                depends_on_json=excluded.depends_on_json,
                inputs_json=excluded.inputs_json,outputs_json=excluded.outputs_json,
                requires_review=excluded.requires_review,updated_at=excluded.updated_at""",
            (step_id, plan_id, index, step_key, title, detail, action,
             json.dumps(arguments, ensure_ascii=False), json.dumps(depends_on, ensure_ascii=False),
             json.dumps(inputs, ensure_ascii=False), json.dumps(outputs, ensure_ascii=False),
             requires_review, "pending", now),
        )
        step_ids.append(step_id)
    conn.commit()
    conn.close()
    return step_ids

class PlanPaused(Exception):
    """Raised at a safe checkpoint when the user requested plan pause."""

class PlanCancelled(Exception):
    """Raised at a safe checkpoint when the user requested plan cancellation."""

def update_execution_plan(plan_id: str, status: str | None = None, edited_text: str | None = None,
                          execution_run_id: str | None = None, error: str | None = None,
                          plan: dict[str, Any] | None = None) -> None:
    allowed = {"draft", "approved", "executing", "paused", "completed", "failed", "cancelled"}
    if status is not None and status not in allowed:
        raise ValueError(f"Unsupported plan status: {status}")
    fields = []
    values: list[Any] = []
    for name, value in (("status", status), ("edited_text", edited_text),
                        ("execution_run_id", execution_run_id), ("error", error)):
        if value is not None:
            fields.append(f"{name}=?")
            values.append(value)
    if plan is not None:
        fields.append("plan_json=?")
        values.append(json.dumps(plan, ensure_ascii=False))
    if not fields:
        return
    fields.append("updated_at=?")
    values.append(utc_now())
    values.append(plan_id)
    conn = connect()
    conn.execute(f"UPDATE agent_plans SET {', '.join(fields)} WHERE plan_id=?", tuple(values))
    conn.commit()
    conn.close()

def save_agent_label_suggestions(output: dict[str, Any], run_id: str,
                                 context: dict[str, Any] | None = None) -> tuple[list[str], list[str]]:
    """Persist AI label suggestions while keeping them out of strict filters until reviewed."""
    suggestions = output.get("label_suggestions", []) if isinstance(output, dict) else []
    if not isinstance(suggestions, list):
        return [], ["label_suggestions 不是数组"]
    saved, warnings = [], []
    context = context if isinstance(context, dict) else {}
    default_subject = str(context.get("candidate_id") or context.get("study_id") or "").strip()
    default_type = "literature_candidate" if context.get("candidate_id") else "peptide_observation"
    for index, item in enumerate(suggestions, 1):
        if not isinstance(item, dict):
            warnings.append(f"第 {index} 条标签建议不是对象")
            continue
        key = str(item.get("label_key") or "").strip()
        subject_id = str(item.get("subject_id") or item.get("entity_id") or default_subject).strip()
        subject_type = str(item.get("subject_type") or default_type).strip()
        if not key or not subject_id:
            warnings.append(f"第 {index} 条标签建议缺少 label_key 或 subject_id")
            continue
        try:
            assignment_id = save_label_assignment(
                subject_type, subject_id, key, source=str(item.get("source") or "ai"),
                ai_confidence=str(item.get("ai_confidence") or "weak").lower(),
                evidence_strength=str(item.get("evidence_strength") or "unknown").lower(),
                locator_status=str(item.get("locator_status") or "missing").lower(),
                evidence_ids=item.get("evidence_ids") if isinstance(item.get("evidence_ids"), list) else ([str(item.get("evidence_id"))] if item.get("evidence_id") else []),
                locator=str(item.get("locator") or ""), quote=str(item.get("quote") or ""),
                rationale=str(item.get("rationale") or ""), uncertainty=str(item.get("uncertainty") or ""),
                review_status="suggested", run_id=run_id,
            )
        except Exception as exc:
            warnings.append(f"第 {index} 条标签建议未保存：{exc}")
            continue
        saved.append(assignment_id)
    return saved, warnings

def save_agent_new_label_proposals(output: dict[str, Any], run_id: str,
                                   context: dict[str, Any] | None = None) -> tuple[list[str], list[str]]:
    """Persist model-discovered concepts until a human accepts or merges them."""
    suggestions = output.get("new_label_proposals", []) if isinstance(output, dict) else []
    if not isinstance(suggestions, list):
        return [], ["new_label_proposals 不是数组"]
    context = context if isinstance(context, dict) else {}
    default_subject = str(context.get("candidate_id") or context.get("study_id") or "").strip()
    default_type = "literature_candidate" if context.get("candidate_id") else "paper"
    saved, warnings = [], []
    conn = connect()
    now = utc_now()
    for index, raw in enumerate(suggestions, 1):
        if not isinstance(raw, dict):
            warnings.append(f"第 {index} 条新标签候选不是对象")
            continue
        name = str(raw.get("label_name") or raw.get("proposed_name") or raw.get("name") or "").strip()
        description = str(raw.get("description") or raw.get("definition") or "").strip()
        if not name or not description:
            warnings.append(f"第 {index} 条新标签候选缺少名称或定义")
            continue
        key = _new_label_key(name, str(raw.get("label_key") or raw.get("proposed_key") or ""))
        evidence_ids = raw.get("evidence_ids") if isinstance(raw.get("evidence_ids"), list) else ([raw.get("evidence_id")] if raw.get("evidence_id") else [])
        evidence_ids = [str(value).strip() for value in evidence_ids if str(value).strip()]
        aliases = raw.get("aliases") if isinstance(raw.get("aliases"), list) else []
        criteria = raw.get("criteria") if isinstance(raw.get("criteria"), dict) else {}
        matches = _label_relation_matches(key, name, description)
        relation = raw.get("relation") if isinstance(raw.get("relation"), dict) else {}
        relation = {"suggested": str(relation.get("suggested") or raw.get("relation_hint") or "new"), "matches": matches}
        proposal_id = stable_id("labelproposal", f"{run_id}|{default_subject}|{key}|{index}")
        conn.execute(
            "INSERT OR REPLACE INTO label_proposals(proposal_id,run_id,subject_type,subject_id,proposed_key,proposed_name,group_key,scope,description,aliases_json,criteria_json,evidence_ids_json,locator_status,locator,quote,rationale,uncertainty,ai_confidence,evidence_strength,relation_json,review_status,reviewer,reviewed_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (proposal_id, str(run_id or ""), str(raw.get("subject_type") or default_type), str(raw.get("subject_id") or default_subject),
             key, name, str(raw.get("group_key") or "custom"), str(raw.get("scope") or "both"), description,
             json.dumps([str(value).strip() for value in aliases if str(value).strip()], ensure_ascii=False),
             json.dumps(criteria, ensure_ascii=False), json.dumps(evidence_ids, ensure_ascii=False),
             str(raw.get("locator_status") or ("fulltext" if evidence_ids else "missing")), str(raw.get("locator") or ""),
             str(raw.get("quote") or ""), str(raw.get("rationale") or "论文中出现未被现有标签覆盖的概念"),
             str(raw.get("uncertainty") or ""), str(raw.get("ai_confidence") or "weak"),
             str(raw.get("evidence_strength") or "unknown"), json.dumps(relation, ensure_ascii=False),
             "suggested", "", None, now, now),
        )
        saved.append(proposal_id)
    conn.commit()
    conn.close()
    return saved, warnings

def _attach_peptide_origin_classifier(conn: sqlite3.Connection, candidate_id: str,
                                      payload: dict[str, Any], study_id: str,
                                      evidence_ids: list[str]) -> dict[str, Any] | None:
    """Persist a separately namespaced classifier suggestion without class edits."""
    try:
        from peptide_classifier import classifier_status, predict

        artifact_dir = _peptide_origin_classifier_artifact_dir()
        if classifier_status(artifact_dir).get("status") != "ready":
            return None
        candidate_row = conn.execute(
            "SELECT run_id FROM candidate_observations WHERE candidate_id=?",
            (candidate_id,),
        ).fetchone()
        material = _peptide_origin_agent_material(
            conn, str(candidate_row["run_id"] or "") if candidate_row else "", study_id,
            str(payload.get("entity_id") or ""),
            str(payload.get("peptide") or payload.get("peptide_sequence") or ""),
            evidence_ids,
        )
        prediction = predict(
            payload, material["evidence_text"], artifact_dir,
            agent_context=material["agent_context"],
        )
        prediction["evidence"] = {
            "evidence_ids": material["evidence_ids"],
            "locations": material["locations"],
            "quotes": material["quotes"],
            "stage_count": material["stage_count"],
            "used_agent_intermediate_context": material["has_intermediate_context"],
            "agent_context_preview": material["agent_context"][:1500],
            "purpose": "输入包含 Agent 阶段事实和对应原文证据；类别建议仍需审核",
        }
        payload["origin_classifier"] = prediction
        conn.execute(
            "UPDATE candidate_observations SET payload_json=? WHERE candidate_id=?",
            (json.dumps(payload, ensure_ascii=False), candidate_id),
        )
        return prediction
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:500]}

def deduplicate_peptide_candidates(conn: sqlite3.Connection, study_id: str = "") -> dict[str, Any]:
    """Merge retry-created peptide candidates for the same paper and sequence.

    Agent retries intentionally create new run checkpoints, but a retry must
    not create a second review row for the same peptide.  The newest completed
    row is the canonical row; older rows contribute missing fields and evidence
    IDs.  Published rows are never touched.  Superseded rows are ARCHIVED, not
    deleted: physical evidence rows must remain auditable forever.
    """
    clauses = ["data_profile='peptide_observation'", ACTIVE_RECORD_SQL]
    params: list[Any] = []
    if str(study_id or "").strip():
        clauses.append("study_id=?")
        params.append(str(study_id).strip())
    rows = conn.execute(
        "SELECT * FROM candidate_observations WHERE " + " AND ".join(clauses) + " ORDER BY created_at DESC",
        tuple(params),
    ).fetchall()
    groups: dict[tuple[str, str], list[tuple[sqlite3.Row, dict[str, Any]]]] = defaultdict(list)
    for row in rows:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        sequence = _peptide_candidate_key(payload.get("peptide_sequence") or payload.get("peptide"))
        paper = str(row["study_id"] or "").strip()
        if sequence:
            groups[(paper, sequence)].append((row, payload))

    review_rank = {"published": 4, "approved": 3, "pending": 2, "rejected": 1}
    extraction_rank = {"completed": 2, "incomplete": 1}
    id_map: dict[str, str] = {}
    merged_groups = 0
    archived_rows = 0
    for (_paper, sequence), group in groups.items():
        if len(group) < 2:
            continue
        published = [item for item in group if str(item[0]["review_status"] or "").lower() == "published"]
        # Two independently published records may be intentional formal links;
        # leave that rare case for human review instead of deleting either one.
        if len(published) > 1:
            continue
        ranked = sorted(
            group,
            key=lambda item: (
                review_rank.get(str(item[0]["review_status"] or "").lower(), 0),
                extraction_rank.get(str(item[0]["extraction_status"] or "").lower(), 0),
                str(item[0]["created_at"] or ""),
            ),
            reverse=True,
        )
        canonical_row, canonical_payload = ranked[0]
        merged_payload = dict(canonical_payload)
        # A mutation->peptide claim is only valid when scope, evidence ids,
        # locator and quote all come from the SAME extraction row.  Copy the
        # whole triad from the first row that has one; never stitch it
        # together field by field from different rows.
        mutation_keys = (
            "mutation_evidence_scope", "mutation_evidence_ids", "mutation_locator",
            "mutation_quote", "mutation_rationale",
        )

        def _triad_from_row(source_row: sqlite3.Row) -> dict[str, Any]:
            try:
                ids_value = json.loads(str(source_row["mutation_evidence_ids"] or "[]"))
            except (TypeError, ValueError, json.JSONDecodeError):
                ids_value = []
            return {
                "mutation_evidence_scope": str(source_row["mutation_evidence_scope"] or ""),
                "mutation_evidence_ids": ids_value if isinstance(ids_value, list) else [],
                "mutation_locator": str(source_row["mutation_locator"] or ""),
                "mutation_quote": str(source_row["mutation_quote"] or ""),
                "mutation_rationale": str(source_row["mutation_rationale"] or ""),
            }

        merged_triad = {key: merged_payload.get(key) for key in mutation_keys}
        for key, value in _triad_from_row(canonical_row).items():
            if merged_triad.get(key) in (None, "", [], {}):
                merged_triad[key] = value
        if not any(str(merged_triad.get(key) or "").strip() for key in mutation_keys):
            for source_row, _source_payload in ranked[1:]:
                triad = _triad_from_row(source_row)
                if any(str(value or "").strip() for value in triad.values()):
                    merged_triad = triad
                    break
        merged_payload.update(merged_triad)
        evidence_ids: list[str] = []
        for row, payload in ranked:
            try:
                values = json.loads(str(row["evidence_ids"] or "[]"))
            except (TypeError, ValueError, json.JSONDecodeError):
                values = []
            if isinstance(values, list):
                for value in values:
                    value = str(value or "").strip()
                    if value and value not in evidence_ids:
                        evidence_ids.append(value)
            for key, value in payload.items():
                if key in mutation_keys:
                    continue
                if key not in merged_payload or merged_payload.get(key) in (None, "", [], {}):
                    if value not in (None, "", [], {}):
                        merged_payload[key] = value
                elif key.endswith("evidence_ids") and isinstance(value, list) and isinstance(merged_payload.get(key), list):
                    merged_payload[key] = list(dict.fromkeys([*merged_payload[key], *value]))
        # Normalise the copied triad and write it to the real columns as well:
        # the mapping queue reads the columns, not the JSON payload.
        mutation_values = _mutation_evidence_fields(merged_payload)
        merged_payload.update(mutation_values)
        merged_payload["peptide"] = str(merged_payload.get("peptide") or sequence)
        merged_payload["peptide_sequence"] = str(merged_payload.get("peptide_sequence") or merged_payload["peptide"])
        merged_payload["peptide_key"] = stable_id("peptide", sequence)
        classification = _classification_fields(merged_payload)
        canonical_id = str(canonical_row["candidate_id"])
        conn.execute(
            "UPDATE candidate_observations SET run_id=?,payload_json=?,evidence_ids=?,"
            "extraction_status=?,provisional_class=?,confirmed_class=?,classification_status=?,"
            "classification_basis=?,classification_confidence=?,classification_evidence_ids=?,"
            "classification_locator=?,classification_quote=?,classification_rationale=?,"
            "original_origin_text=?,classification_version=?,"
            "mutation_evidence_scope=?,mutation_evidence_ids=?,mutation_locator=?,"
            "mutation_quote=?,mutation_rationale=? WHERE candidate_id=?",
            (
                str(canonical_row["run_id"] or ""), json.dumps(merged_payload, ensure_ascii=False),
                json.dumps(evidence_ids, ensure_ascii=False),
                str(canonical_row["extraction_status"] or "incomplete"),
                classification.get("provisional_class"), classification.get("confirmed_class"),
                classification.get("classification_status"), classification.get("classification_basis"),
                classification.get("classification_confidence"),
                json.dumps(classification.get("classification_evidence_ids") or [], ensure_ascii=False),
                classification.get("classification_locator"), classification.get("classification_quote"),
                classification.get("classification_rationale"), classification.get("original_origin_text"),
                classification.get("classification_version"),
                mutation_values["mutation_evidence_scope"],
                json.dumps(mutation_values["mutation_evidence_ids"], ensure_ascii=False),
                mutation_values["mutation_locator"], mutation_values["mutation_quote"],
                mutation_values["mutation_rationale"], canonical_id,
            ),
        )
        for row, _payload in ranked[1:]:
            duplicate_id = str(row["candidate_id"])
            id_map[duplicate_id] = canonical_id
            if str(row["review_status"] or "").lower() == "published":
                continue
            conn.execute(
                "UPDATE candidate_observations SET record_status=? WHERE candidate_id=?",
                (SUPERSEDED_RECORD_STATUS, duplicate_id),
            )
            archived_rows += 1
        id_map[canonical_id] = canonical_id
        merged_groups += 1

    if id_map:
        states = conn.execute(
            "SELECT candidate_id,candidate_observation_ids FROM literature_processing_state "
            "WHERE data_profile='peptide_observation'"
        ).fetchall()
        for state in states:
            try:
                values = json.loads(str(state["candidate_observation_ids"] or "[]"))
            except (TypeError, ValueError, json.JSONDecodeError):
                values = []
            if not isinstance(values, list):
                continue
            updated = list(dict.fromkeys(id_map.get(str(value), str(value)) for value in values))
            if updated != values:
                conn.execute(
                    "UPDATE literature_processing_state SET candidate_observation_ids=?,updated_at=? WHERE candidate_id=?",
                    (json.dumps(updated, ensure_ascii=False), utc_now(), str(state["candidate_id"])),
                )
    return {
        "merged_groups": merged_groups,
        "archived_rows": archived_rows,
        "removed_rows": archived_rows,  # legacy key; rows are archived, never deleted
        "id_map": id_map,
    }

def search_candidate_observations_page(query: str = "", source: str = "",
                                       limit: int = 100, offset: int = 0,
                                       source_type: str = "literature", journal: str = "",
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
    """Browse un-published paper observations without exposing them as formal data."""
    conn = connect()
    clauses: list[str] = []
    params: list[Any] = []
    if review_status:
        clauses.append("review_status=?")
        params.append(review_status)
    if source_type:
        clauses.append("source_type=?")
        params.append(source_type)
    if source:
        clauses.append("source_database=?")
        params.append(source)
    if journal:
        clauses.append("lower(journal) LIKE ?")
        params.append(f"%{journal.lower()}%")
    rows = conn.execute(
        "SELECT * FROM candidate_observations "
        + (f"WHERE {' AND '.join(clauses)} " if clauses else "")
        + "ORDER BY created_at DESC",
        tuple(params),
    ).fetchall()
    conn.close()
    label_index = _label_assignment_index() if label_keys else {}
    query_value = str(query or "").strip().lower()
    output: list[dict[str, Any]] = []
    for raw_row in rows:
        item = _candidate_observation_local_row(raw_row)
        if query_value:
            searchable = json.dumps(item, ensure_ascii=False).lower()
            if query_value not in searchable:
                continue
        if journal and journal.lower() not in str(item.get("journal") or "").lower():
            continue
        if antigen_class and antigen_class not in {
            str(item.get("antigen_class") or ""), str(item.get("provisional_class") or ""),
            str(item.get("confirmed_class") or ""),
        }:
            continue
        if not _tags_match(evidence_tags, item.get("evidence_tags"), tag_match_mode):
            continue
        if not _tags_match(antigen_evidence_tags, item.get("antigen_evidence_tags"), tag_match_mode):
            continue
        subject_keys = [("peptide_observation", str(item.get("entity_id") or "")), ("literature_candidate", str(item.get("candidate_id") or ""))]
        if not _label_filter_matches(label_index, subject_keys, label_keys, label_match_mode, label_ai_confidence_min, label_evidence_strength_min, label_locator_statuses, include_metadata_labels):
            continue
        if label_keys:
            item["label_assignments"] = [
                *label_index.get(subject_keys[0], []),
                *label_index.get(subject_keys[1], []),
            ]
        output.append(item)
    total = len(output)
    start = max(0, int(offset))
    end = start + max(1, int(limit))
    return {"rows": output[start:end], "total_count": total}

def search_literature_candidates_page(query: str = "", source: str = "",
                                      limit: int = 100, offset: int = 0,
                                      source_type: str = "literature", journal: str = "",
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
    """Browse discovered papers and their download/extraction state locally."""
    conn = connect()
    clauses: list[str] = []
    params: list[Any] = []
    if source:
        clauses.append("source=?")
        params.append(source)
    if journal:
        clauses.append("lower(journal) LIKE ?")
        params.append(f"%{journal.lower()}%")
    rows = conn.execute(
        "SELECT * FROM literature_candidates "
        + (f"WHERE {' AND '.join(clauses)} " if clauses else "")
        + "ORDER BY last_seen_at DESC, first_seen_at DESC",
        tuple(params),
    ).fetchall()
    label_rows = conn.execute(
        "SELECT candidate_id,namespace,label_key,label_value,review_status FROM literature_labels"
    ).fetchall()
    conn.close()
    # Formal records use confirmed labels only.  Suggested labels remain
    # visible on candidate/review pages and cannot leak into the formal view.
    label_index = _label_assignment_index(include_suggested=False) if label_keys else {}
    labels_by_candidate: dict[str, list[dict[str, Any]]] = {}
    for label in label_rows:
        labels_by_candidate.setdefault(str(label["candidate_id"]), []).append(dict(label))

    query_value = str(query or "").strip().lower()
    output: list[dict[str, Any]] = []
    for raw_row in rows:
        row = dict(raw_row)
        if source_type and source_type != "literature":
            continue
        try:
            metadata = json.loads(row.get("metadata_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        candidate_labels = labels_by_candidate.get(str(row.get("candidate_id") or ""), [])
        evidence_values = [
            str(item.get("label_key") or item.get("label_value") or "")
            for item in candidate_labels
            if str(item.get("namespace") or "") in {"evidence", "evidence_tags"}
        ]
        antigen_values = [
            str(item.get("label_key") or item.get("label_value") or "")
            for item in candidate_labels
            if str(item.get("namespace") or "") in {"antigen_evidence", "antigen_evidence_tags"}
        ]
        provenance_values = [
            str(item.get("label_key") or item.get("label_value") or "")
            for item in candidate_labels
            if str(item.get("namespace") or "") in {"provenance", "source"}
        ]
        reference = (
            f"PMID:{row.get('pmid')}" if row.get("pmid") else
            f"DOI:{row.get('doi')}" if row.get("doi") else
            str(row.get("external_id") or "")
        )
        item = {
            "source_database": "literature",
            "source_table_or_view": "literature_candidates",
            "source_record_id": row.get("candidate_id") or "",
            "dedup_pair_key": "",
            "source_type": "literature",
            "journal": row.get("journal") or "",
            "source_reference": reference,
            "raw_file": row.get("downloaded_path") or "",
            "evidence_tags": list(dict.fromkeys(value for value in evidence_values if value)),
            "antigen_evidence_tags": list(dict.fromkeys(value for value in antigen_values if value)),
            "provenance_tags": list(dict.fromkeys(value for value in provenance_values if value)),
            "antigen_class": metadata.get("antigen_class") or "",
            "antigen_description": metadata.get("antigen_description") or "",
            "evidence_tag_status": str(row.get("label_status") or "pending"),
            "validation_flags": [],
            "review_status": "pending",
            "title": row.get("title") or "",
            "pmid": row.get("pmid") or "",
            "doi": row.get("doi") or "",
            "abstract_text": row.get("abstract_text") or metadata.get("abstract_text") or "",
            "download_status": row.get("download_status") or "not_requested",
            "fulltext_status": row.get("fulltext_status") or "unknown",
            "extraction_status": row.get("extraction_status") or "pending",
            "evidence_coverage_status": row.get("evidence_coverage_status") or "unknown",
            "candidate_id": row.get("candidate_id") or "",
        }
        item["label_assignments"] = label_index.get(("literature_candidate", str(row.get("candidate_id") or "")), []) if label_keys else []
        if query_value and query_value not in json.dumps(item, ensure_ascii=False).lower():
            continue
        if review_status and review_status not in {"pending", ""}:
            continue
        if antigen_class and str(item.get("antigen_class") or "") != antigen_class:
            continue
        if not _tags_match(evidence_tags, item.get("evidence_tags"), tag_match_mode):
            continue
        if not _tags_match(antigen_evidence_tags, item.get("antigen_evidence_tags"), tag_match_mode):
            continue
        if not _label_filter_matches(label_index, [("literature_candidate", str(row.get("candidate_id") or ""))], label_keys, label_match_mode, label_ai_confidence_min, label_evidence_strength_min, label_locator_statuses, include_metadata_labels):
            continue
        output.append(item)
    total = len(output)
    start = max(0, int(offset))
    end = start + max(1, int(limit))
    return {"rows": output[start:end], "total_count": total}

def _ensure_master_record_index() -> sqlite3.Connection | None:
    """Build/reuse a compact SQLite index for the large immutable master CSV."""
    if not DATA.exists():
        return None
    conn: sqlite3.Connection | None = None
    try:
        stat = DATA.stat()
        signature = f"{stat.st_size}:{stat.st_mtime_ns}"
        MASTER_INDEX_DB.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(MASTER_INDEX_DB), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        current = conn.execute("SELECT value FROM index_meta WHERE key='source_signature'").fetchone()
        ready = conn.execute("SELECT value FROM index_meta WHERE key='ready'").fetchone()
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='master_records'").fetchone()
        if current and ready and ready[0] == "1" and current[0] == signature and exists:
            fts_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='master_records_fts'"
            ).fetchone()
            if not fts_exists:
                try:
                    fts_columns = ",".join(["row_id UNINDEXED", *MASTER_INDEX_COLUMNS])
                    conn.execute(f"CREATE VIRTUAL TABLE master_records_fts USING fts5({fts_columns})")
                    conn.execute(
                        "INSERT INTO master_records_fts(row_id," + ",".join(MASTER_INDEX_COLUMNS) + ") "
                        "SELECT row_id," + ",".join(MASTER_INDEX_COLUMNS) + " FROM master_records"
                    )
                    conn.commit()
                except sqlite3.OperationalError:
                    conn.rollback()
            return conn
        conn.execute("DROP TABLE IF EXISTS master_records")
        column_sql = ", ".join(f"{column} TEXT NOT NULL DEFAULT ''" for column in MASTER_INDEX_COLUMNS)
        conn.execute(f"CREATE TABLE master_records(row_id INTEGER PRIMARY KEY AUTOINCREMENT,{column_sql})")
        conn.execute("CREATE INDEX idx_master_source ON master_records(source_database)")
        conn.execute("CREATE INDEX idx_master_source_type ON master_records(source_type)")
        conn.execute("CREATE INDEX idx_master_journal ON master_records(journal)")
        conn.execute("DELETE FROM index_meta")
        conn.execute("INSERT INTO index_meta(key,value) VALUES ('source_signature',?),('ready','0')", (signature,))
        placeholders = ",".join("?" for _ in MASTER_INDEX_COLUMNS)
        fields = ",".join(MASTER_INDEX_COLUMNS)
        with DATA.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            batch: list[tuple[str, ...]] = []
            for raw in reader:
                batch.append(tuple(str(raw.get(column, "") or "") for column in MASTER_INDEX_COLUMNS))
                if len(batch) >= 5000:
                    conn.executemany(f"INSERT INTO master_records({fields}) VALUES ({placeholders})", batch)
                    conn.commit()
                    batch.clear()
            if batch:
                conn.executemany(f"INSERT INTO master_records({fields}) VALUES ({placeholders})", batch)
        try:
            fts_columns = ",".join(["row_id UNINDEXED", *MASTER_INDEX_COLUMNS])
            conn.execute(f"CREATE VIRTUAL TABLE master_records_fts USING fts5({fts_columns})")
            conn.execute(
                "INSERT INTO master_records_fts(row_id," + ",".join(MASTER_INDEX_COLUMNS) + ") "
                "SELECT row_id," + ",".join(MASTER_INDEX_COLUMNS) + " FROM master_records"
            )
        except sqlite3.OperationalError:
            # SQLite builds without FTS5 still retain the regular index.
            pass
        conn.execute("UPDATE index_meta SET value='1' WHERE key='ready'")
        conn.commit()
        return conn
    except Exception:
        if conn is not None:
            conn.close()
        return None

def search_records(query: str, source: str = "", limit: int = 100, offset: int = 0,
                   antigen_class: str = "",
                   antigen_evidence_tags: list[str] | None = None,
                   source_type: str = "", journal: str = "",
                   evidence_tags: list[str] | None = None,
                   tag_match_mode: str = "all") -> list[dict[str, str]]:
    query = query.strip().lower()
    if not DATA.exists():
        return []
    index_conn = _ensure_master_record_index()
    usecols = list(MASTER_INDEX_COLUMNS)
    if index_conn is not None:
        clauses: list[str] = []
        params: list[Any] = []
        if source:
            clauses.append("source_database=?")
            params.append(source)
        if source_type:
            clauses.append("source_type=?")
            params.append(source_type)
        if journal:
            clauses.append("lower(journal) LIKE ?")
            params.append(f"%{journal.lower()}%")
        if antigen_class:
            clauses.append("antigen_class=?")
            params.append(antigen_class)
        for field, requested in (("evidence_tags", evidence_tags), ("antigen_evidence_tags", antigen_evidence_tags)):
            requested_values = [str(tag).lower() for tag in (requested or []) if str(tag).strip()]
            if requested_values:
                tag_clauses = [f"lower({field}) LIKE ?" for _ in requested_values]
                joiner = " OR " if str(tag_match_mode or "all").lower() == "any" else " AND "
                clauses.append("(" + joiner.join(tag_clauses) + ")")
                params.extend(f"%{tag}%" for tag in requested_values)
        if query:
            # Substring matching must agree with count_local_records (which
            # uses ``query in field``). FTS5 prefix matching only finds tokens
            # that START with the term, so peptide/CDR3 fragments such as
            # "ILGFVFTL" or "IVGGNEQ" returned no rows even though hundreds of
            # matching records exist -> the page looked empty while the count
            # showed thousands. Use LIKE over the indexed columns so the row
            # query and the total count apply the identical filter.
            token = f"%{query}%"
            clauses.append("(" + " OR ".join(f"lower({field}) LIKE ?" for field in usecols) + ")")
            params.extend([token] * len(usecols))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([max(1, int(limit)), max(0, int(offset))])
        rows = index_conn.execute(
            f"SELECT {','.join(usecols)} FROM master_records {where} LIMIT ? OFFSET ?",
            tuple(params),
        ).fetchall()
        index_conn.close()
        output = [dict(row) for row in rows]
        return [
            row for row in output
            if _tags_match(evidence_tags, row.get("evidence_tags", ""), tag_match_mode)
            and _tags_match(antigen_evidence_tags, row.get("antigen_evidence_tags", ""), tag_match_mode)
        ][:max(1, int(limit))]

    # Compatibility fallback if the index cannot be built.
    matches: list[dict[str, str]] = []
    matched_count = 0
    with DATA.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for raw in reader:
            row = {key: str(raw.get(key, "") or "") for key in usecols}
            if source and row["source_database"] != source:
                continue
            if source_type and row.get("source_type", "") != source_type:
                continue
            if journal and journal.lower() not in row.get("journal", "").lower():
                continue
            if not _tags_match(evidence_tags, row.get("evidence_tags", ""), tag_match_mode):
                continue
            if antigen_class and row.get("antigen_class", "") != antigen_class:
                continue
            if not _tags_match(antigen_evidence_tags, row.get("antigen_evidence_tags", ""), tag_match_mode):
                continue
            if query and not any(query in row[key].lower() for key in usecols):
                continue
            if matched_count < max(0, offset):
                matched_count += 1
                continue
            matches.append(row)
            matched_count += 1
            if len(matches) >= limit:
                break
    return matches[:limit]

def search_imported_records(query: str, source: str = "", limit: int = 100, offset: int = 0,
                            source_type: str = "", journal: str = "",
                            evidence_tags: list[str] | None = None,
                            review_status: str = "", antigen_class: str = "",
                            antigen_evidence_tags: list[str] | None = None,
                            tag_match_mode: str = "all") -> list[dict[str, str]]:
    """Search normalized records created by the desktop import workflow."""
    needle = f"%{query.strip().lower()}%"
    conn = connect()
    clauses = []
    params: list[Any] = []
    if query.strip():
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
    if evidence_tags:
        tag_clauses = ["r.evidence_tags LIKE ?" for _ in evidence_tags]
        clauses.append("(" + (" OR " if tag_match_mode == "any" else " AND ").join(tag_clauses) + ")")
        params.extend(f'%"{tag}"%' for tag in evidence_tags)
    if antigen_evidence_tags:
        tag_clauses = ["lower(r.normalized_json) LIKE ?" for _ in antigen_evidence_tags]
        clauses.append("(" + (" OR " if tag_match_mode == "any" else " AND ").join(tag_clauses) + ")")
        params.extend(f'%\"{tag.lower()}\"%' for tag in antigen_evidence_tags)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([max(0, limit), max(0, offset)])
    rows = conn.execute(
        f"SELECT r.*,b.source_database AS batch_source_database,b.path,b.release FROM imported_records r JOIN import_batches b ON b.batch_id=r.batch_id {where} ORDER BY r.row_number LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    conn.close()
    output = []
    for row in rows:
        normalized = json.loads(row["normalized_json"] or "{}")
        def list_value(value: Any) -> list[Any]:
            if isinstance(value, list):
                return value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                    return parsed if isinstance(parsed, list) else []
                except (TypeError, ValueError, json.JSONDecodeError):
                    return []
            return []
        output.append({
            "record_id": row["record_id"],
            "observation_id": "",
            "source_database": row["source_database"] or row["batch_source_database"],
            "source_table_or_view": "imported_records",
            "source_record_id": normalized.get("source_record_id") or row["source_record_id"] or f"row:{row['row_number']}",
            "dedup_pair_key": row["pair_key"],
            "tcr_alpha_cdr3": normalized.get("tcr_alpha_cdr3", ""),
            "tcr_beta_cdr3": normalized.get("tcr_beta_cdr3", ""),
            "peptide": normalized.get("peptide", ""),
            "mhc_allele": normalized.get("mhc_allele", ""),
            "binding_outcome_as_reported": normalized.get("binding_outcome_as_reported", ""),
            "source_reference": normalized.get("source_reference", ""),
            "raw_file": row["path"],
            "batch_id": row["batch_id"],
            "row_number": str(row["row_number"]),
            "raw_json": row["raw_json"],
            "source_type": row["source_type"] or "database",
            "journal": row["journal"] or "",
            "evidence_tags": json.loads(row["evidence_tags"] or "[]"),
            "evidence_ids": list_value(normalized.get("evidence_ids")),
            "evidence_sources": list_value(normalized.get("evidence_sources")),
            "antigen_class": normalized.get("antigen_class", ""),
            "antigen_description": normalized.get("antigen_description", ""),
            "antigen_evidence_tags": normalized.get("antigen_evidence_tags", []),
            "antigen_class_conflicts": normalized.get("antigen_class_conflicts", []),
            "validation_flags": json.loads(row["validation_flags"] or "[]"),
            "review_status": row["review_status"],
        })
    if evidence_tags or antigen_evidence_tags:
        output = [
            item for item in output
            if _tags_match(evidence_tags, item.get("evidence_tags"), tag_match_mode)
            and _tags_match(antigen_evidence_tags, item.get("antigen_evidence_tags"), tag_match_mode)
        ]
    return output

def search_observations(query: str, source: str = "", limit: int = 100, offset: int = 0,
                        source_type: str = "", journal: str = "",
                        evidence_tags: list[str] | None = None,
                        antigen_class: str = "",
                        antigen_evidence_tags: list[str] | None = None,
                        tag_match_mode: str = "all",
                        label_keys: list[str] | None = None,
                        label_match_mode: str = "all",
                        label_ai_confidence_min: str = "",
                        label_evidence_strength_min: str = "",
                        label_locator_statuses: list[str] | None = None,
                        include_metadata_labels: bool = True) -> list[dict[str, Any]]:
    """Search published SQLite observations using the same row shape as other views."""
    needle = f"%{query.strip().lower()}%"
    conn = connect()
    clauses = []
    params: list[Any] = []
    if query.strip():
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
        # JSON values are not SQL patterns inside the quoted value. Search
        # the serialized payload broadly, then apply the exact journal
        # substring check below after decoding it.
        params.append(f"%{journal.strip().lower()}%")
    if evidence_tags:
        tag_clauses = ["o.payload_json LIKE ?" for _ in evidence_tags]
        clauses.append("(" + (" OR " if tag_match_mode == "any" else " AND ").join(tag_clauses) + ")")
        params.extend(f'%\"{tag}\"%' for tag in evidence_tags)
    if antigen_class.strip():
        clauses.append("(lower(o.payload_json) LIKE ? OR lower(o.payload_json) LIKE ? OR lower(o.payload_json) LIKE ?)")
        class_value = antigen_class.strip().lower()
        params.extend([
            f'%\"antigen_class\": \"{class_value}\"%',
            f'%\"provisional_class\": \"{class_value}\"%',
            f'%\"confirmed_class\": \"{class_value}\"%',
        ])
    if antigen_evidence_tags:
        tag_clauses = ["lower(o.payload_json) LIKE ?" for _ in antigen_evidence_tags]
        clauses.append("(" + (" OR " if tag_match_mode == "any" else " AND ").join(tag_clauses) + ")")
        params.extend(f'%\"{tag.lower()}\"%' for tag in antigen_evidence_tags)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([max(1, limit), max(0, offset)])
    rows = conn.execute(
        f"SELECT o.* FROM observations o {where} ORDER BY o.published_at DESC LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    conn.close()
    label_index = _label_assignment_index() if label_keys else {}
    output = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if str(payload.get("data_profile") or "") == "peptide_observation":
            if _normalise_extraction_status(payload.get("extraction_status"), "incomplete") != "completed":
                continue
        record_source_type = str(payload.get("source_type") or "database")
        record_journal = str(payload.get("journal") or "")
        record_tags = payload.get("evidence_tags") or []
        if source_type and record_source_type != source_type:
            continue
        if journal and journal.lower() not in record_journal.lower():
            continue
        if not _tags_match(evidence_tags, record_tags, tag_match_mode):
            continue
        record_antigen_class = str(payload.get("antigen_class") or "")
        if antigen_class and antigen_class not in {
            record_antigen_class, str(payload.get("provisional_class") or ""), str(payload.get("confirmed_class") or ""),
        }:
            continue
        record_antigen_tags = payload.get("antigen_evidence_tags") or []
        if not _tags_match(antigen_evidence_tags, record_antigen_tags, tag_match_mode):
            continue
        if not _label_filter_matches(
            label_index,
            [("peptide_observation", str(payload.get("entity_id") or "")), ("formal_observation", str(row["observation_id"] or ""))],
            label_keys, label_match_mode, label_ai_confidence_min, label_evidence_strength_min,
            label_locator_statuses, include_metadata_labels,
        ):
            continue
        output.append({
            "observation_id": row["observation_id"],
            "record_id": "",
            "source_database": row["source_database"],
            "source_table_or_view": row["source_table_or_view"] or "observations",
            "source_record_id": row["source_record_id"] or payload.get("source_record_id", ""),
            "dedup_pair_key": row["pair_key"] or payload.get("pair_key", ""),
            "tcr_alpha_cdr3": payload.get("tcr_alpha_cdr3", ""),
            "tcr_beta_cdr3": payload.get("tcr_beta_cdr3", ""),
            "peptide": payload.get("peptide", ""),
            "mhc_allele": payload.get("mhc_allele", ""),
            "binding_outcome_as_reported": payload.get("binding_outcome_as_reported", ""),
            "source_reference": payload.get("source_reference", ""),
            "raw_file": payload.get("raw_file", ""),
            "source_file_id": row["source_file_id"] or payload.get("source_file_id", ""),
            "source_sha256": row["source_sha256"] or payload.get("source_sha256", ""),
            "source_release": row["source_release"] or payload.get("source_release", ""),
            "source_row_number": row["source_row_number"] or payload.get("source_row_number", ""),
            "source_type": record_source_type,
            "journal": record_journal,
            "evidence_tags": record_tags if isinstance(record_tags, list) else [],
            "evidence_ids": payload.get("evidence_ids") if isinstance(payload.get("evidence_ids"), list) else [],
            "evidence_sources": payload.get("evidence_sources") if isinstance(payload.get("evidence_sources"), list) else [],
            "antigen_class": record_antigen_class,
            "antigen_description": str(payload.get("antigen_description") or ""),
            "antigen_evidence_tags": record_antigen_tags if isinstance(record_antigen_tags, list) else [],
            "antigen_class_conflicts": payload.get("antigen_class_conflicts") if isinstance(payload.get("antigen_class_conflicts"), list) else [],
            "validation_flags": payload.get("validation_flags") if isinstance(payload.get("validation_flags"), list) else [],
            "review_status": "published",
            "published_at": row["published_at"],
            "version": row["version"],
            "label_assignments": [
                *label_index.get(("peptide_observation", str(payload.get("entity_id") or "")), []),
                *label_index.get(("formal_observation", str(row["observation_id"] or "")), []),
            ] if label_keys else [],
        })
        if len(output) >= limit:
            break
    return output

def search_literature_observation_page(query: str = "", source: str = "",
                                       limit: int = 100, offset: int = 0,
                                       journal: str = "",
                                       evidence_tags: list[str] | None = None,
                                       review_status: str = "",
                                       antigen_class: str = "",
                                       antigen_evidence_tags: list[str] | None = None,
                                       tag_match_mode: str = "all",
                                       label_keys: list[str] | None = None,
                                       label_match_mode: str = "all",
                                       label_ai_confidence_min: str = "",
                                       label_evidence_strength_min: str = "",
                                       label_locator_statuses: list[str] | None = None,
                                       include_metadata_labels: bool = True) -> dict[str, Any]:
    """Browse literature observations from both candidate and formal layers.

    The master CSV is the imported database inventory and normally has no
    literature rows.  A literature source filter in the local browser should
    still reveal extracted paper observations, whether they are awaiting
    publication or already published.  Published candidate rows are omitted
    when their formal observation exists, preventing the same paper result
    from appearing twice.
    """
    candidate_result = search_candidate_observations_page(
        query=query, source=source, limit=100000, offset=0,
        source_type="literature", journal=journal,
        evidence_tags=evidence_tags, review_status=review_status,
        antigen_class=antigen_class,
        antigen_evidence_tags=antigen_evidence_tags,
        tag_match_mode=tag_match_mode,
        label_keys=label_keys,
        label_match_mode=label_match_mode,
        label_ai_confidence_min=label_ai_confidence_min,
        label_evidence_strength_min=label_evidence_strength_min,
        label_locator_statuses=label_locator_statuses,
        include_metadata_labels=include_metadata_labels,
    )
    formal_rows = search_observations(
        query=query, source=source, limit=100000, offset=0,
        source_type="literature", journal=journal,
        evidence_tags=evidence_tags, antigen_class=antigen_class,
        antigen_evidence_tags=antigen_evidence_tags,
        tag_match_mode=tag_match_mode,
        label_keys=label_keys,
        label_match_mode=label_match_mode,
        label_ai_confidence_min=label_ai_confidence_min,
        label_evidence_strength_min=label_evidence_strength_min,
        label_locator_statuses=label_locator_statuses,
        include_metadata_labels=include_metadata_labels,
    )
    formal_source_ids = {
        str(row.get("source_record_id") or "")
        for row in formal_rows
        if str(row.get("source_record_id") or "").strip()
    }
    combined = list(formal_rows)
    for row in candidate_result.get("rows") or []:
        candidate_id = str(row.get("candidate_id") or row.get("source_record_id") or "")
        if candidate_id in formal_source_ids:
            continue
        combined.append(row)
    if review_status:
        combined = [
            row for row in combined
            if str(row.get("review_status") or "") == review_status
        ]
    combined.sort(
        key=lambda row: str(row.get("published_at") or row.get("created_at") or ""),
        reverse=True,
    )
    total = len(combined)
    start = max(0, int(offset))
    end = start + max(1, int(limit))
    return {"rows": combined[start:end], "total_count": total}

def search_pubmed(term: str, retmax: int = 20, retstart: int = 0,
                  mindate: str = "", maxdate: str = "") -> list[str]:
    params = {"db": "pubmed", "term": term, "retmode": "json", "retmax": retmax,
              "retstart": max(0, int(retstart)), "sort": "date"}
    if mindate:
        params["mindate"] = str(mindate)
        params["datetype"] = "pdat"
    if maxdate:
        params["maxdate"] = str(maxdate)
        params["datetype"] = "pdat"
    response = requests.get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        params=params,
        timeout=20,
    )
    response.raise_for_status()
    return response.json().get("esearchresult", {}).get("idlist", [])

def _literature_item_candidate_id(item: dict[str, Any]) -> str:
    """Derive the same stable candidate identity used during persistence."""
    pmid = str(item.get("pmid") or "").strip()
    doi = str(item.get("doi") or "").strip().lower().replace("https://doi.org/", "")
    title = str(item.get("title") or "").strip()
    external_id = str(item.get("external_id") or pmid or doi or title).strip()
    canonical_value = pmid or doi or re.sub(r"\W+", "", title.lower()) or external_id
    if not canonical_value:
        return ""
    return stable_id("lit", stable_id("paper", canonical_value))

def _year_from_date(value: Any) -> str:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return match.group(0) if match else ""

def _europepmc_download_urls(pmcid: str, advertised_url: str = "") -> list[str]:
    """Return stable full-text endpoints for one Europe PMC article.

    The public ``?pdf=render`` endpoint is useful in a browser but can return
    403 to scripted clients.  The REST XML endpoint is preferable for
    extraction because it preserves article sections and table text; PDF and
    the advertised URL remain fallbacks for records where XML is unavailable.
    """
    value = str(pmcid or "").strip()
    if value and not value.upper().startswith("PMC"):
        value = f"PMC{value}"
    urls: list[str] = []
    if value:
        urls.extend([
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/{value}/fullTextXML",
            f"https://www.ncbi.nlm.nih.gov/pmc/articles/{value}/pdf/",
            f"https://europepmc.org/articles/{value}?pdf=render",
            f"https://europepmc.org/articles/{value}",
        ])
    if advertised_url:
        urls.append(str(advertised_url).strip())
    return list(dict.fromkeys(url for url in urls if url))

def _normalise_fulltext_urls(value: Any) -> list[str]:
    """Return unique non-empty full-text URLs from one index record."""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        values = []
    return list(dict.fromkeys(
        str(item).strip() for item in values if _is_http_url(item)
    ))

def _discover_pmcid(record: dict[str, Any], metadata: dict[str, Any]) -> str:
    """Find a PMCID through NCBI's public identifier converter when needed.

    Crossref and OpenAlex often know a DOI but do not include the PMC mirror.
    The converter is free and does not require an API key.  Failures are
    intentionally ignored because publisher and Europe PMC URLs remain valid
    fallback sources.
    """
    existing = str(record.get("pmcid") or metadata.get("pmcid") or "").strip()
    if existing:
        return existing if existing.upper().startswith("PMC") else f"PMC{existing}"
    if str(os.getenv("TCR_PMHC_LOOKUP_PMC", "1")).strip().lower() in {"0", "false", "no"}:
        return ""
    identifiers = []
    pmid = str(record.get("pmid") or "").strip()
    doi = str(record.get("doi") or "").strip().replace("https://doi.org/", "")
    if pmid:
        identifiers.append(pmid)
    if doi:
        identifiers.append(doi)
    if not identifiers:
        return ""
    try:
        response = requests.get(
            "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
            params={"ids": ",".join(identifiers), "format": "json", "versions": "no"},
            headers={"User-Agent": "TCR-pMHC-Workbench/1.0"}, timeout=20,
        )
        response.raise_for_status()
        for item in response.json().get("records", []):
            pmcid = str(item.get("pmcid") or "").strip()
            if pmcid:
                return pmcid if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
    except Exception:
        pass
    return ""

def _pmcid_matches_record(pmcid: str, record: dict[str, Any]) -> bool:
    """Verify a stored PMCID belongs to the candidate's PMID or DOI.

    Older PubMed batches could retain a stale PMCID after an index update. A
    wrong full-text link is more dangerous than an unavailable one because it
    can silently attach evidence from a different paper, so only discard the
    link when the public converter confirms a mismatch. Network failures keep
    the existing value and allow the normal download fallbacks to decide.
    """
    value = str(pmcid or "").strip()
    expected_pmid = str(record.get("pmid") or "").strip()
    expected_doi = str(record.get("doi") or "").strip().lower().replace("https://doi.org/", "")
    if not value or not (expected_pmid or expected_doi):
        return True
    if not value.upper().startswith("PMC"):
        value = f"PMC{value}"
    try:
        response = requests.get(
            "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
            params={"ids": value, "format": "json", "versions": "no"},
            headers={"User-Agent": "TCR-pMHC-Workbench/1.0"}, timeout=20,
        )
        response.raise_for_status()
        records = response.json().get("records", [])
        if not records:
            return False
        for item in records:
            mapped_pmid = str(item.get("pmid") or "").strip()
            mapped_doi = str(item.get("doi") or "").strip().lower().replace("https://doi.org/", "")
            if expected_pmid and mapped_pmid and mapped_pmid == expected_pmid:
                return True
            if expected_doi and mapped_doi and mapped_doi == expected_doi:
                return True
        return False
    except Exception:
        return True

def _openalex_abstract(item: dict[str, Any]) -> str:
    inverted = (item.get("abstract_inverted_index") or item.get("abstractInvertedIndex") or {})
    if not isinstance(inverted, dict):
        return ""
    words: list[tuple[int, str]] = []
    for word, positions in inverted.items():
        for position in positions or []:
            try:
                words.append((int(position), str(word)))
            except (TypeError, ValueError):
                continue
    return " ".join(word for _, word in sorted(words))

def list_literature_candidates(search_id: str = "", status: str = "", limit: int = 100000,
                               statuses: list[str] | None = None,
                               extraction_statuses: list[str] | None = None) -> list[dict[str, Any]]:
    conn = connect()
    clauses, params = [], []
    if search_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM literature_search_hits h "
            "WHERE h.candidate_id=c.candidate_id AND h.search_id=?)"
        )
        params.append(search_id)
    requested_statuses = [str(item).strip() for item in (statuses or []) if str(item).strip()]
    if requested_statuses:
        placeholders = ",".join("?" for _ in requested_statuses)
        clauses.append(f"status IN ({placeholders})")
        params.extend(requested_statuses)
    elif status:
        clauses.append("status=?")
        params.append(status)
    requested_extraction_statuses = [
        str(item).strip() for item in (extraction_statuses or []) if str(item).strip()
    ]
    if requested_extraction_statuses:
        placeholders = ",".join("?" for _ in requested_extraction_statuses)
        clauses.append(f"extraction_status IN ({placeholders})")
        params.extend(requested_extraction_statuses)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 100000)))
    rows = conn.execute(f"SELECT c.* FROM literature_candidates c {where} ORDER BY c.year DESC, c.last_seen_at DESC LIMIT ?", tuple(params)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def literature_processing_profile(profile: str | None = None) -> str:
    return str(literature_data_profile(profile)["key"])

def _record_download_attempt(candidate_id: str, url: str, attempt_no: int,
                             status: str, http_status: int | None = None,
                             content_type: str = "", error: str = "",
                             started_at: str | None = None, finished_at: str | None = None,
                             selected: bool = False) -> str:
    attempt_id = stable_id(
        "download_attempt",
        f"{candidate_id}|{url}|{attempt_no}|{started_at or utc_now()}",
    )
    conn = connect()
    conn.execute(
        "INSERT OR REPLACE INTO literature_download_attempts "
        "(attempt_id,candidate_id,url,attempt_no,status,http_status,content_type,error,started_at,finished_at,selected) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (attempt_id, str(candidate_id), str(url), int(attempt_no), str(status),
         http_status, str(content_type or ""), str(error or "")[:2000],
         started_at or utc_now(), finished_at, int(bool(selected))),
    )
    conn.commit()
    conn.close()
    return attempt_id

def _find_valid_literature_cache(record: dict[str, Any], stored_path: Path | None = None) -> Path | None:
    """Find a valid cache after a database is moved between application builds."""
    candidates: list[Path] = []
    if stored_path and str(stored_path).strip():
        try:
            # Keep the stable candidate filename but relocate it to this build.
            candidates.append(_literature_cache_dir() / stored_path.name)
        except (OSError, ValueError):
            pass
        candidates.append(stored_path)
    candidate_id = str(record.get("candidate_id") or "").strip()
    if candidate_id:
        try:
            candidates.extend(_literature_cache_dir().glob(f"{candidate_id}.*"))
        except (OSError, ValueError):
            pass
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if _is_valid_literature_cache(record, path):
            return path
    return None

def _download_extension(url: str, content_type: str, content: bytes) -> str:
    """Choose a stable extension so cached files can be opened by reviewers."""
    lowered_type = str(content_type or "").lower()
    lowered_url = str(url or "").lower()
    # Content signatures take precedence over a misleading URL suffix.  A
    # number of repository PDF routes return an HTML error or login page.
    if content[:5] == b"%PDF-" or "application/pdf" in lowered_type:
        return ".pdf"
    if "xml" in lowered_type or content.lstrip().startswith((b"<?xml", b"<!DOCTYPE")):
        return ".xml"
    if "json" in lowered_type or content.lstrip().startswith(b"{"):
        return ".json"
    if "pdf" in lowered_url:
        return ".html"
    return ".html"

def download_literature_candidate(candidate_id: str, include_abstract: bool = False,
                                  force: bool = False,
                                  retry_attempts: int = 2,
                                  cancel_callback=None) -> dict[str, Any]:
    """Download one accessible paper (or optional abstract) into the cache.

    The URL, local path, SHA-256 and byte count are retained on the candidate
    row.  A paywalled or unavailable paper remains a metadata-only candidate;
    no guessed full text is created.
    """
    candidate_key = str(candidate_id or "").strip()
    if not candidate_key:
        raise ValueError("candidate_id 不能为空")
    if callable(cancel_callback) and cancel_callback():
        return {"candidate_id": candidate_key, "download_status": "cancelled", "last_error": "用户请求停止当前下载"}
    conn = connect()
    row = conn.execute("SELECT * FROM literature_candidates WHERE candidate_id=?", (candidate_key,)).fetchone()
    if not row:
        conn.close()
        raise KeyError(f"Unknown literature candidate: {candidate_key}")
    record = dict(row)
    existing_path = Path(str(record.get("downloaded_path") or ""))
    cached_path = None if force else _find_valid_literature_cache(record, existing_path)
    fulltext_status = str(record.get("fulltext_status") or "").strip().lower()
    cache_is_usable = bool(cached_path) and (fulltext_status != "abstract_downloaded" or include_abstract)
    if not force and cache_is_usable:
        if str(cached_path) != str(existing_path):
            conn.execute(
                "UPDATE literature_candidates SET download_status='downloaded',downloaded_path=?,last_error='' WHERE candidate_id=?",
                (str(cached_path), candidate_key),
            )
            conn.commit()
        elif str(record.get("download_status") or "").strip().lower() != "downloaded":
            conn.execute(
                "UPDATE literature_candidates SET download_status='downloaded',last_error='' WHERE candidate_id=?",
                (candidate_key,),
            )
            conn.commit()
        conn.close()
        return {
            **record,
            "download_status": "cached",
            "cache_hit": True,
            "downloaded_path": str(cached_path),
        }

    fulltext_url = str(record.get("fulltext_url") or "").strip()
    abstract_url = str(record.get("abstract_url") or "").strip()
    # Older direct-PubMed batches were saved before abstract_url became a
    # first-class field.  Recover it from the stable PMID endpoint so those
    # rows can be retried without running the search again.
    if not abstract_url and str(record.get("pmid") or "").strip():
        try:
            abstract_url = pubmed_abstract_url(str(record.get("pmid") or "").strip())
            abstract_conn = connect()
            abstract_conn.execute(
                "UPDATE literature_candidates SET abstract_url=? WHERE candidate_id=? AND COALESCE(abstract_url,'')=''",
                (abstract_url, candidate_key),
            )
            abstract_conn.commit()
            abstract_conn.close()
            record["abstract_url"] = abstract_url
        except Exception:
            abstract_url = ""
    source_urls: list[str] = []
    try:
        metadata = json.loads(record.get("metadata_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    pmcid = str(record.get("pmcid") or metadata.get("pmcid") or "").strip()
    advertised = str(metadata.get("advertised_fulltext_url") or "").strip()
    if not pmcid:
        pmc_match = re.search(
            r"\b(PMC\d+)\b",
            " ".join((fulltext_url, advertised, json.dumps(metadata, ensure_ascii=False))),
            flags=re.IGNORECASE,
        )
        pmcid = pmc_match.group(1) if pmc_match else ""
    stale_pmcid = bool(pmcid and not _pmcid_matches_record(pmcid, record))
    if stale_pmcid:
        # Do not send a known-wrong paper URL to the extractor. Clear the
        # stale metadata so a later retry will not rediscover it locally.
        pmcid = ""
        fulltext_url = ""
        record["fulltext_url"] = ""
        record["open_access"] = 0
        metadata.pop("pmcid", None)
        metadata["fulltext_urls"] = []
    stored_urls = _normalise_fulltext_urls(metadata.get("fulltext_urls"))
    source_urls.extend(stored_urls)
    if pmcid:
        source_urls.extend(_europepmc_download_urls(pmcid, advertised))
    if _is_http_url(fulltext_url):
        source_urls.append(fulltext_url)
    source_urls.extend(url for url in _literature_fallback_urls(record) if _is_http_url(url))
    # A Crossref/OpenAlex record can advertise OA without exposing a PMCID.
    # Resolve its PMID/DOI through the public NCBI converter before giving up.
    has_indexed_open_location = bool(
        record.get("open_access")
        or metadata.get("open_access")
        or metadata.get("is_oa")
        or stored_urls
    )
    if not pmcid and has_indexed_open_location:
        pmcid = _discover_pmcid(record, metadata)
        if pmcid:
            source_urls.extend(_europepmc_download_urls(pmcid, advertised))
    if pmcid:
        metadata["pmcid"] = pmcid
    metadata_urls = _normalise_fulltext_urls(source_urls)
    if metadata_urls:
        metadata["fulltext_urls"] = metadata_urls
    if stale_pmcid:
        record["metadata_json"] = json.dumps(metadata, ensure_ascii=False)
        conn.execute(
            "UPDATE literature_candidates SET metadata_json=?,fulltext_url='',open_access=0 WHERE candidate_id=?",
            (record["metadata_json"], candidate_key),
        )
        conn.commit()
    elif pmcid or metadata_urls:
        record["metadata_json"] = json.dumps(metadata, ensure_ascii=False)
        conn.execute(
            "UPDATE literature_candidates SET metadata_json=?,open_access=CASE WHEN ?<>'' THEN 1 ELSE open_access END WHERE candidate_id=?",
            (record["metadata_json"], pmcid, candidate_key),
        )
        conn.commit()
    if not source_urls and include_abstract and abstract_url:
        if _is_http_url(abstract_url):
            source_urls.append(abstract_url)
    elif include_abstract and _is_http_url(abstract_url) and abstract_url not in source_urls:
        # An index may advertise an open-access landing page that rejects
        # scripted downloads. Let the user opt into an abstract-only fallback
        # instead of sending that failed URL to the AI extractor.
        source_urls.append(abstract_url)
    # Wiley TDM URLs are advertised by some indexes as full text, but they
    # require a publisher token that this application does not possess. Keep
    # the metadata and try other public endpoints instead of recording a
    # predictable 400 error for every such paper.
    source_urls = [
        url for url in source_urls
        if _is_http_url(url) and not _is_protected_fulltext_url(url)
    ]
    source_urls = list(dict.fromkeys(source_urls))
    if not source_urls:
        unavailable_reason = (
            "没有可下载的开放全文地址；如需继续抽取，请勾选‘无全文时处理摘要’"
            if not include_abstract else
            "没有可下载的开放全文或摘要地址"
        )
        conn.execute(
            "UPDATE literature_candidates SET download_status='unavailable',last_error=? WHERE candidate_id=?",
            (unavailable_reason, candidate_key),
        )
        conn.commit()
        conn.close()
        return {**record, "download_status": "unavailable", "last_error": unavailable_reason}

    conn.execute(
        "UPDATE literature_candidates SET download_status='downloading',last_error='' WHERE candidate_id=?",
        (candidate_key,),
    )
    conn.commit()
    conn.close()
    errors: list[str] = []
    transient_statuses = {408, 425, 429, 500, 502, 503, 504}
    attempts = max(0, min(int(retry_attempts), 4))
    for source_url in source_urls:
        for attempt in range(attempts + 1):
            if callable(cancel_callback) and cancel_callback():
                return {**record, "download_status": "cancelled", "last_error": "用户请求停止当前下载"}
            attempt_started = utc_now()
            _record_download_attempt(candidate_key, source_url, attempt + 1, "running", started_at=attempt_started)
            response = None
            try:
                response = _download_request_with_cancel(
                    source_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TCR-pMHC-Workbench/1.0",
                        "Accept": "application/pdf,application/xml,text/xml,text/html,*/*",
                        "Accept-Language": "en-US,en;q=0.8",
                        "Referer": "https://europepmc.org/",
                    },
                    timeout=60,
                    cancel_callback=cancel_callback,
                )
                status_code = int(response.status_code)
                if status_code in transient_statuses and attempt < attempts:
                    _record_download_attempt(
                        candidate_key, source_url, attempt + 1, "retrying",
                        http_status=status_code, content_type=str(response.headers.get("content-type", "")),
                        error=f"HTTP {status_code}，准备重试", started_at=attempt_started, finished_at=utc_now(),
                    )
                    for _ in range(min(8, 2 ** attempt)):
                        if callable(cancel_callback) and cancel_callback():
                            return {**record, "download_status": "cancelled", "last_error": "用户请求停止当前下载"}
                        time.sleep(1)
                    continue
                response.raise_for_status()
                content = response.content
                if not content:
                    raise ValueError("下载内容为空")
                if len(content) > 100 * 1024 * 1024:
                    raise ValueError("下载内容超过 100 MB，已拒绝保存")
                extension = _download_extension(source_url, str(response.headers.get("content-type", "")), content)
                if extension == ".html":
                    html_probe = content[:200000].decode("utf-8", errors="ignore").lower()
                    blocked_markers = (
                        "preparing to download", "cloudpmc-viewer", "enable javascript",
                        "access denied", "captcha", "pow_challenge", "checking your browser",
                        "verify you are human", "just a moment", "javascript required",
                        "web application firewall", "please wait",
                    )
                    if any(marker in html_probe for marker in blocked_markers):
                        raise ValueError("返回的是访问验证或下载提示页，不是论文正文")
                cache_dir = _literature_cache_dir()
                target = cache_dir / f"{candidate_key}{extension}"
                temporary = target.with_suffix(target.suffix + ".part")
                temporary.write_bytes(content)
                temporary.replace(target)
                # A browser landing page can return 200 while containing no paper
                # text. Discard it and continue to the next PMCID endpoint.
                parsed = _persist_downloaded_evidence(
                    {**record, "candidate_id": candidate_key}, target, source_url,
                )
                if not parsed.get("evidence"):
                    target.unlink(missing_ok=True)
                    detail = str(parsed.get("error") or "返回内容没有可定位正文")
                    raise ValueError(detail)
                digest = hashlib.sha256(content).hexdigest()
                now = utc_now()
                source_kind = "abstract" if source_url == abstract_url else "fulltext"
                conn = connect()
                conn.execute(
                    "UPDATE literature_candidates SET download_status='downloaded',downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,downloaded_at=?,fulltext_status=?,fulltext_url=?,last_error='' WHERE candidate_id=?",
                    (str(target), digest, len(content), now,
                     "downloaded" if source_kind == "fulltext" else "abstract_downloaded", source_url, candidate_key),
                )
                conn.commit()
                conn.close()
                _record_download_attempt(
                    candidate_key, source_url, attempt + 1, "downloaded",
                    http_status=status_code, content_type=str(response.headers.get("content-type", "")),
                    started_at=attempt_started, finished_at=now, selected=True,
                )
                return {
                    **record, "download_status": "downloaded", "downloaded_path": str(target),
                    "downloaded_sha256": digest, "downloaded_bytes": len(content),
                    "downloaded_at": now, "fulltext_status": (
                        "downloaded" if source_kind == "fulltext" else "abstract_downloaded"
                    ), "source_url": source_url,
                    "fulltext_url": source_url,
                    "download_evidence_count": len(parsed.get("evidence", [])),
                }
            except DownloadCancelled:
                _record_download_attempt(
                    candidate_key, source_url, attempt + 1, "cancelled",
                    started_at=attempt_started, finished_at=utc_now(),
                    error="用户请求停止当前下载",
                )
                return {**record, "download_status": "cancelled", "last_error": "用户请求停止当前下载"}
            except requests.RequestException as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in transient_statuses and attempt < attempts:
                    _record_download_attempt(
                        candidate_key, source_url, attempt + 1, "retrying",
                        http_status=status_code, error=str(exc), started_at=attempt_started, finished_at=utc_now(),
                    )
                    for _ in range(min(8, 2 ** attempt)):
                        if callable(cancel_callback) and cancel_callback():
                            return {**record, "download_status": "cancelled", "last_error": "用户请求停止当前下载"}
                        time.sleep(1)
                    continue
                errors.append(f"{source_url}: {str(exc)[:500]}")
                _record_download_attempt(
                    candidate_key, source_url, attempt + 1, "failed",
                    http_status=status_code, error=str(exc), started_at=attempt_started, finished_at=utc_now(),
                )
                break
            except Exception as exc:
                errors.append(f"{source_url}: {str(exc)[:500]}")
                _record_download_attempt(
                    candidate_key, source_url, attempt + 1, "failed",
                    http_status=int(response.status_code) if "response" in locals() and response is not None else None,
                    content_type=str(response.headers.get("content-type", "")) if "response" in locals() and response is not None else "",
                    error=str(exc), started_at=attempt_started, finished_at=utc_now(),
                )
                break
    # Search results often retain a usable abstract even when every full-text
    # endpoint returns a publisher verification page.  Preserve that abstract
    # as an explicitly marked, auditable source instead of treating the paper
    # as an unusable download.  The extraction pipeline will mark all fields
    # as abstract-only, so it cannot be mistaken for full-text evidence.
    abstract_text = str(record.get("abstract_text") or metadata.get("abstract_text") or "").strip()
    if include_abstract and len(abstract_text) >= 80:
        try:
            cache_dir = _literature_cache_dir()
            target = cache_dir / f"{candidate_key}.abstract.txt"
            target.write_text(abstract_text, encoding="utf-8")
            abstract_source = abstract_url or f"abstract://{candidate_key}"
            parsed = _persist_downloaded_evidence(
                {**record, "candidate_id": candidate_key}, target, abstract_source,
            )
            if parsed.get("evidence"):
                content = target.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
                now = utc_now()
                conn = connect()
                conn.execute(
                    "UPDATE literature_candidates SET download_status='downloaded',downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,downloaded_at=?,fulltext_status='abstract_downloaded',fulltext_url=?,last_error='' WHERE candidate_id=?",
                    (str(target), digest, len(content), now, abstract_source, candidate_key),
                )
                conn.commit()
                conn.close()
                return {
                    **record, "download_status": "downloaded", "downloaded_path": str(target),
                    "downloaded_sha256": digest, "downloaded_bytes": len(content),
                    "downloaded_at": now, "fulltext_status": "abstract_downloaded",
                    "source_url": abstract_source, "fulltext_url": abstract_source,
                    "download_evidence_count": len(parsed.get("evidence", [])),
                    "abstract_fallback": True,
                }
        except Exception as exc:
            errors.append(f"已保存摘要回退失败：{str(exc)[:500]}")
    error_text = "；".join(errors)[:2000] or "所有开放全文地址均下载失败"
    access_unavailable = bool(errors) and all(_is_access_unavailable_error(item) for item in errors)
    final_status = "unavailable" if access_unavailable else "error"
    conn = connect()
    conn.execute(
        "UPDATE literature_candidates SET download_status=?,fulltext_status=?,last_error=? WHERE candidate_id=?",
        (final_status, "unavailable" if access_unavailable else "error", error_text, candidate_key),
    )
    conn.commit()
    conn.close()
    return {**record, "download_status": final_status, "last_error": error_text}

def _jats_structural_units(content: bytes) -> list[dict[str, Any]]:
    """Extract table rows, table-level relational units, and section paragraphs.

    Keeps column markers (``C1:``/``C2:``) so the model can see which value sits
    in which column, and a row number in the locator so ``classify_anchor`` can
    auto-verify an attributed row as ``row_id_only``.
    """
    try:
        root = ET.fromstring(content)
    except (ET.ParseError, ValueError):
        return []

    units: list[dict[str, Any]] = []
    hla_marker = re.compile(r"HLA-[ABC][∗*]\d{2}:\d{2}", re.IGNORECASE)
    aa_run = re.compile(r"\b[ACDEFGHIKLMNPQRSTVWY]{8,15}\b")
    for table_index, table in enumerate(_iter_xml_elements(root, "table-wrap"), start=1):
        label = _xml_child_text(table, "label")
        caption = _xml_child_text(table, "caption")
        table_label = f"Table {label}" if label else f"Table {table_index}"
        base_locator = table_label + (f" ({caption[:60]})" if caption else "")
        peptide_rows: list[str] = []
        for row_index, row in enumerate(_iter_xml_elements(table, "tr"), start=1):
            cells = [
                " ".join("".join(cell.itertext()).split())
                for cell in row
                if _xml_local_name(cell.tag) in ("td", "th")
            ]
            if not any(cells):
                continue
            row_text = " | ".join(
                f"C{column_index}: {cell}" for column_index, cell in enumerate(cells, start=1) if cell
            )
            # A peptide row must pair an 8-15mer amino-acid token with an
            # explicit peptide/epitope/antigen/control marker or an HLA allele.
            # Reagent rows such as ``anti-human CD8-PerCP`` or ``β-Actin``
            # contain short氨基酸样 tokens but are not peptide entries; keeping
            # them would balloon the table-level relational unit past the
            # model budget and dilute the real peptides.
            aa_tokens = [
                token for token in aa_run.findall(row_text.upper())
                if token not in {"PEPTIDE", "ANTIGEN", "SEQUENCE", "TABLE"}
                and sum(token.count(vowel) for vowel in "AEIOU") <= 4
            ]
            has_peptide = bool(aa_tokens) and bool(
                hla_marker.search(row_text)
                or re.search(r"\b(?:peptide|epitope|antigen|ligand|neoantigen|control)\b", row_text, re.IGNORECASE)
            )
            units.append({
                "locator": f"{base_locator} row {row_index}",
                "quote": row_text,
                "unit_kind": "table_row",
                "has_peptide": has_peptide,
            })
            if has_peptide:
                peptide_rows.append(f"row {row_index}: {row_text}")
        # A table-level unit keeps every peptide row of the same table in one
        # context, so the model can judge experiment-vs-control relationships
        # (for example the ``irrelevant control`` marker on a shared table).
        if peptide_rows:
            units.append({
                "locator": f"{base_locator} peptide rows (relational unit)",
                "quote": "\n".join(peptide_rows),
                "unit_kind": "table_relation",
                "has_peptide": True,
            })
    for section_index, section in enumerate(_iter_xml_elements(root, "sec"), start=1):
        title = _xml_child_text(section, "title")
        for paragraph_index, paragraph in enumerate(
            [_xml_child_text(p, "") or " ".join("".join(p.itertext()).split()).strip()
             for p in _iter_xml_elements(section, "p")],
            start=1,
        ):
            if len(paragraph) < 40:
                continue
            locator_base = f"Section {title[:50]}" if title else f"Section {section_index}"
            units.append({
                "locator": f"{locator_base} para {paragraph_index}",
                "quote": paragraph,
                "unit_kind": "section_para",
                "has_peptide": False,
            })
    return units

def _pdf_structural_units(path: Path) -> list[dict[str, Any]]:
    """Extract table rows from a PDF via PyMuPDF ``find_tables``.

    Falls back to an empty list on any parser limitation; page-block evidence
    and sequence recovery remain the safety net for PDFs without tables.
    """
    try:
        import fitz  # type: ignore
        document = fitz.open(str(path))
    except (ImportError, RuntimeError, ValueError, OSError):
        return []
    units: list[dict[str, Any]] = []
    try:
        for page_number, page in enumerate(document, start=1):
            try:
                found = page.find_tables()
            except (AttributeError, RuntimeError, ValueError):
                continue
            for table_index, table in enumerate(getattr(found, "tables", []) or [], start=1):
                try:
                    rows = table.extract()
                except (RuntimeError, ValueError):
                    continue
                base_locator = f"page {page_number} table {table_index}"
                peptide_rows: list[str] = []
                for row_index, cells in enumerate(rows or [], start=1):
                    values = [str(cell or "").replace("\n", " ").strip() for cell in cells]
                    if not any(values):
                        continue
                    row_text = " | ".join(
                        f"C{index}: {value}" for index, value in enumerate(values, start=1) if value
                    )
                    aa_tokens = [
                        token for token in re.findall(r"\b[ACDEFGHIKLMNPQRSTVWY]{8,15}\b", row_text.upper())
                        if sum(token.count(vowel) for vowel in "AEIOU") <= 4
                    ]
                    has_peptide = bool(aa_tokens) and bool(
                        re.search(r"HLA-[ABC][∗*]\d{2}:\d{2}", row_text, re.IGNORECASE)
                        or re.search(r"\b(?:peptide|epitope|antigen|ligand|neoantigen|control)\b", row_text, re.IGNORECASE)
                    )
                    units.append({
                        "locator": f"{base_locator} row {row_index}",
                        "quote": row_text,
                        "unit_kind": "table_row",
                        "has_peptide": has_peptide,
                    })
                    if has_peptide:
                        peptide_rows.append(f"row {row_index}: {row_text}")
                if peptide_rows:
                    units.append({
                        "locator": f"{base_locator} peptide rows (relational unit)",
                        "quote": "\n".join(peptide_rows),
                        "unit_kind": "table_relation",
                        "has_peptide": True,
                    })
    finally:
        try:
            document.close()
        except RuntimeError:
            pass
    return units

def provider_from_name(name: str, base_url: str | None = None, protocol: str | None = None,
                       reasoning_effort: str | None = None) -> Provider:
    provider_id = str(name or "openai").strip().lower()
    aliases = {"openai", "codebestie", "custom", "openai_official", "custom_compatible",
               "deepseek", "deepseek_official", "deepseek官方"}
    if provider_id in aliases:
        return OpenAIProvider(
            base_url=base_url, protocol=protocol, provider_id=provider_id,
            reasoning_effort=reasoning_effort,
        )
    raise ValueError(f"Unsupported provider: {name}")

def save_agent_proposals(output: dict[str, Any], run_id: str) -> list[str]:
    """Persist model proposals after repairing or dropping bad citations.

    Relays occasionally truncate the final character of a supplied evidence ID
    (for example ``ev_abc...123`` instead of ``ev_abc...123f``).  A single bad
    citation must not discard an otherwise valid paper extraction.  Exact IDs
    remain preferred; a missing ID is repaired only when it is a unique prefix
    of one stored evidence ID.  Proposals with no verifiable evidence are
    skipped and reported for review.
    """
    proposal_ids = []
    warnings: list[str] = []
    conn = connect()
    try:
        for index, proposal in enumerate(output.get("proposals", [])):
            if not isinstance(proposal, dict):
                warnings.append(f"proposal[{index}] 不是对象，已跳过")
                continue
            raw_evidence_ids = proposal.get("evidence_ids", [])
            if not isinstance(raw_evidence_ids, list):
                raw_evidence_ids = [raw_evidence_ids] if raw_evidence_ids else []
            evidence_ids = list(dict.fromkeys(
                str(item).strip() for item in raw_evidence_ids if str(item).strip()
            ))
            locator = str(proposal.get("locator") or "").strip()
            if not evidence_ids or not locator:
                warnings.append(f"proposal[{index}] 缺少 evidence_ids 或 locator，已跳过")
                continue
            repaired: list[str] = []
            unresolved: list[str] = []
            for evidence_id in evidence_ids:
                exact = conn.execute(
                    "SELECT evidence_id FROM evidence_items WHERE evidence_id=? LIMIT 1",
                    (evidence_id,),
                ).fetchone()
                if exact:
                    repaired.append(str(exact[0]))
                    continue
                # Only repair a deterministic truncation.  Never perform a
                # fuzzy substring match that could attach evidence from a
                # different paper or section.
                prefix_rows = conn.execute(
                    "SELECT evidence_id FROM evidence_items WHERE evidence_id LIKE ? ORDER BY evidence_id LIMIT 2",
                    (evidence_id + "%",),
                ).fetchall()
                if len(prefix_rows) == 1:
                    repaired.append(str(prefix_rows[0][0]))
                    warnings.append(
                        f"proposal[{index}] 将截断 evidence_id {evidence_id} 修复为 {prefix_rows[0][0]}"
                    )
                else:
                    unresolved.append(evidence_id)
            if unresolved or not repaired:
                warnings.append(
                    f"proposal[{index}] 引用了无法验证的 evidence_id：{', '.join(unresolved[:5]) or '无可用证据'}；已跳过"
                )
                continue
            proposal["evidence_ids"] = list(dict.fromkeys(repaired))
            proposal_ids.append(save_proposal(
                run_id,
                str(proposal.get("entity_type") or "observation"),
                str(proposal.get("entity_id") or ""),
                str(proposal.get("field_name", "")),
                proposal.get("original_value"),
                proposal.get("proposed_value"),
                repaired,
                str(proposal.get("rationale", "")),
                str(proposal.get("uncertainty", "")),
                "candidate",
                str(locator),
            ))
    finally:
        conn.close()
    if warnings:
        existing = output.get("proposal_persistence_warnings")
        if not isinstance(existing, list):
            existing = []
        output["proposal_persistence_warnings"] = existing + warnings
    return proposal_ids

def _fill_missing_proposal_entities(output: dict[str, Any], context: dict[str, Any]) -> None:
    """Give proposals deterministic review entities when the model omits IDs.

    Smaller models often omit ``entity_id`` even after the schema reminder.
    A missing ID must not make an otherwise evidence-backed paper fail, but it
    also must not be random: reruns for the same study and data profile should
    remain comparable. Peptide profiles use the most recent explicit peptide
    as the block boundary; explicit IDs supplied by the model are preserved.
    """
    proposals = output.get("proposals")
    if not isinstance(proposals, list):
        return
    study = str(
        context.get("study_id")
        or context.get("scope")
        or context.get("source_reference")
        or context.get("source")
        or "paper"
    ).strip()
    profile = str(context.get("data_profile") or "tcr_pmhc").strip() or "tcr_pmhc"
    fallback_id = stable_id("paper_entity", f"{study}|{profile}")
    current_peptide_entity = ""
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        if str(proposal.get("entity_id") or "").strip():
            continue
        field = _candidate_payload_field(str(proposal.get("field_name") or ""))
        value = proposal.get("proposed_value")
        if profile == "peptide_observation" and field in {"peptide", "peptide_sequence"}:
            peptide = str(value or "").strip()
            if peptide and peptide.lower() not in {"null", "none", "unknown", "未提取", "未报告"}:
                peptide_token = re.sub(r"\s+", "", peptide).upper()
                current_peptide_entity = stable_id(
                    "peptide_entity", f"{study}|{profile}|{peptide_token}"
                )
                proposal["entity_id"] = current_peptide_entity
                continue
        # Smaller models often emit fields in peptide blocks but omit the
        # block identifier. Attach following fields to the most recent
        # explicit peptide; fields before the first peptide stay paper-level.
        proposal["entity_id"] = current_peptide_entity or fallback_id

def _fill_missing_label_entities(output: dict[str, Any], context: dict[str, Any]) -> None:
    """Attach omitted label subjects to the deterministic peptide block IDs."""
    labels = output.get("label_suggestions") if isinstance(output, dict) else None
    if not isinstance(labels, list):
        return
    proposal_entities = []
    for proposal in output.get("proposals", []) if isinstance(output.get("proposals"), list) else []:
        entity_id = str(proposal.get("entity_id") or "").strip() if isinstance(proposal, dict) else ""
        if entity_id and entity_id not in proposal_entities:
            proposal_entities.append(entity_id)
    study_id = str(context.get("candidate_id") or context.get("study_id") or context.get("scope") or "").strip()
    profile = str(context.get("data_profile") or "peptide_observation").strip()
    for label in labels:
        if not isinstance(label, dict) or str(label.get("subject_id") or label.get("entity_id") or "").strip():
            continue
        subject_type = str(label.get("subject_type") or "peptide_observation").strip()
        if subject_type in {"paper", "literature_candidate"} and study_id:
            label["subject_id"] = study_id
            label["subject_type"] = "literature_candidate" if context.get("candidate_id") else subject_type
        elif profile == "peptide_observation" and len(proposal_entities) == 1:
            label["subject_id"] = proposal_entities[0]
            label["subject_type"] = "peptide_observation"

def save_agent_score_suggestions(output: dict[str, Any], run_id: str,
                                 context: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Persist validated Agent score suggestions as candidate rows.

    Scores are kept separate from field proposals because each score is a
    six-dimensional review object. Invalid or target-free model output is
    reported to the caller and never silently assigned to a record.
    """
    suggestions = output.get("score_suggestions", []) if isinstance(output, dict) else []
    if not isinstance(suggestions, list):
        return [], ["score_suggestions 不是数组"]
    records = context.get("records", []) if isinstance(context, dict) else []
    records = [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []
    by_id: dict[str, dict[str, Any]] = {}
    for record in records:
        entity_id = _score_entity_for_record(record)
        if entity_id:
            by_id[entity_id] = record
            for alias in (record.get("source_record_id"), record.get("record_id"), record.get("observation_id")):
                if str(alias or "").strip():
                    by_id[str(alias).strip()] = record
    saved: list[str] = []
    warnings: list[str] = []
    evidence_conn = connect()
    try:
        for index, suggestion in enumerate(suggestions, start=1):
            if not isinstance(suggestion, dict):
                warnings.append(f"第 {index} 条评分建议不是对象")
                continue
            requested_entity = str(suggestion.get("entity_id") or suggestion.get("record_id") or "").strip()
            record = by_id.get(requested_entity)
            if record is None and len(records) == 1 and not requested_entity:
                record = records[0]
            entity_id = _score_entity_for_record(record or {})
            if not entity_id or (requested_entity and requested_entity not in by_id and record is None):
                warnings.append(f"第 {index} 条评分建议缺少可验证的实体 ID")
                continue
            raw_scores = suggestion.get("scores") if isinstance(suggestion.get("scores"), dict) else suggestion
            scores: dict[str, int] = {}
            invalid = False
            for field in SCORE_FIELDS:
                value = raw_scores.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3:
                    invalid = True
                    break
                scores[field] = value
            if invalid:
                warnings.append(f"第 {index} 条评分建议缺少完整的 0–3 分六维评分")
                continue
            evidence_ids = suggestion.get("evidence_ids", [])
            if not isinstance(evidence_ids, list):
                evidence_ids = []
            requested_evidence = [str(item).strip() for item in evidence_ids if str(item).strip()]
            existing_evidence: set[str] = set()
            if requested_evidence:
                placeholders = ",".join("?" for _ in requested_evidence)
                rows = evidence_conn.execute(
                    f"SELECT evidence_id FROM evidence_items WHERE evidence_id IN ({placeholders})",
                    tuple(requested_evidence),
                ).fetchall()
                existing_evidence = {str(row[0]) for row in rows}
                missing = [item for item in requested_evidence if item not in existing_evidence]
                if missing:
                    warnings.append(f"第 {index} 条评分建议引用了不存在的 evidence_id：{', '.join(missing[:3])}")
            rationale = str(suggestion.get("rationale") or suggestion.get("reason") or "").strip()
            if not rationale:
                warnings.append(f"第 {index} 条评分建议缺少理由，仍保存为待补充候选")
            save_score_proposal(
                entity_id, run_id, scores, rationale, "candidate", "", "candidate",
                [item for item in requested_evidence if item in existing_evidence],
            )
            saved.append(entity_id)
    finally:
        evidence_conn.close()
    return saved, warnings

def run_agent(task_type: str, context: dict[str, Any], mode: str = "candidate",
              provider_name: str = "openai", model: str | None = None,
              existing_run_id: str | None = None,
              base_url: str | None = None, protocol: str | None = None,
              reasoning_effort: str | None = None,
              progress_callback=None, allow_runtime_tools: bool = True,
              persist_result: bool = True, pause_callback=None,
              cancel_callback=None, document_mode: bool = False,
              tool_schemas_override: list[dict[str, Any]] | None = None,
              max_tool_rounds: int = 8,
              defer_finish: bool = False) -> dict[str, Any]:
    """Run the structured curation task through the shared AgentRuntime."""
    from agent_runtime import AgentRuntime

    payload = dict(context or {})
    payload.setdefault("task_type", task_type)
    # A resumable Agent session must keep using the transport that created its
    # checkpoint.  Store only non-secret routing settings in the checkpoint;
    # the API key is intentionally never persisted here.  This prevents a UI
    # change made while a task is paused from silently mixing providers,
    # endpoints, or protocols when the task is resumed.
    stored_provider_config: dict[str, Any] = {}
    if existing_run_id:
        try:
            stored_checkpoint = load_agent_session_checkpoint(str(existing_run_id))
            candidate_config = stored_checkpoint.get("session_context", {}).get("provider_config")
            if isinstance(candidate_config, dict):
                stored_provider_config = dict(candidate_config)
        except Exception:
            stored_provider_config = {}
    if stored_provider_config:
        provider_name = str(stored_provider_config.get("provider_name") or provider_name or "openai")
        model = str(stored_provider_config.get("model") or model or "") or None
        base_url = stored_provider_config.get("base_url") or base_url
        protocol = stored_provider_config.get("protocol") or protocol
        reasoning_effort = stored_provider_config.get("reasoning_effort") or reasoning_effort
    routing_mode = str(stored_provider_config.get("routing_mode") or "")
    routing_models = stored_provider_config.get("routing_models")
    if not isinstance(routing_models, dict):
        routing_models = {}
    caller_routing = payload.get("routing") if isinstance(payload.get("routing"), dict) else {}
    if not routing_mode:
        routing_mode = str(caller_routing.get("mode") or "")
    if not routing_models and isinstance(caller_routing.get("models"), dict):
        routing_models = dict(caller_routing["models"])
    payload["provider_config"] = {
        "provider_name": str(provider_name or "openai"),
        "model": str(model or ""),
        "base_url": str(base_url or ""),
        "protocol": str(protocol or "auto"),
        "reasoning_effort": str(reasoning_effort or "auto"),
        "routing_mode": routing_mode,
        "routing_models": dict(routing_models),
    }
    instruction = str(payload.get("instruction") or payload.get("task") or f"执行 TCR-pMHC 工作流：{task_type}")
    # General Agent routing: choose a bundled skill from the request text when
    # the caller did not pin one. Domain tools remain available in every skill.
    if not str(payload.get("skill_id") or "").strip():
        try:
            from general_agent.skills import choose_skill
            payload["skill_id"] = choose_skill(instruction, task_type)
        except Exception:
            payload["skill_id"] = "tcr-pmhc-workflow"
    # Fixed extraction stages still use the shared Harness, but expose no
    # tools and allow exactly one model turn. This keeps the request bounded
    # without creating a separate provider/session implementation.
    runtime = AgentRuntime(
        max_tool_rounds=(1 if not allow_runtime_tools else max(1, int(max_tool_rounds or 8)))
    )
    runtime_provider_config = {
        "provider_name": provider_name, "model": model,
        "base_url": base_url, "protocol": protocol,
        "reasoning_effort": reasoning_effort,
        "routing_mode": routing_mode,
        "routing_models": dict(routing_models),
    }
    # Interactive Agent runs may expose tools, so they do not enter the
    # fixed extraction branch below. Create the parent run before invoking the
    # shared Harness in that case as well; otherwise the later checkpoint and
    # persistence paths reference an uninitialised run_id on the first turn.
    run_id = str(existing_run_id or "")
    if not run_id and allow_runtime_tools:
        run_id = str(create_run(
            task_type, mode, provider_name, model, instruction,
            data_profile=str(payload.get("data_profile") or ""),
            conversation_id=str(payload.get("conversation_id") or ""),
            skill_id=str(payload.get("skill_id") or "tcr-pmhc-workflow"),
            parent_run_id=str(payload.get("parent_run_id") or ""),
            phase="intent",
        ))
    if document_mode:
        provider_id = str(provider_name or "").strip().lower()
        is_codebestie = provider_id in {"codebestie", "code bestie"}
        # CodeBestie serves the same models over both Responses and Chat
        # Completions. Measured with gpt-6-luna on a 6000-char extraction:
        # Responses ~60s (high) / ~106s (max); Chat Completions ~99s (high)
        # and >116s read timeout (max). The user's stable Codex profile uses
        # wire_api=responses, so default the paper-extraction path to Responses
        # to stay inside the relay's 120-second read window. An explicit
        # protocol choice is always respected.
        requested_protocol = str(protocol or "auto").strip().lower()
        if (
            is_codebestie
            and requested_protocol == "auto"
        ):
            runtime_provider_config["protocol"] = str(
                os.getenv("TCR_PMHC_AGENT_EXTRACTION_PROTOCOL", "responses")
            ).strip().lower()
        # A relay can hold a streaming connection without emitting a first
        # event while the model is reasoning. That becomes a false client-side
        # stream timeout even though a normal response could still complete.
        # Paper extraction is checkpointed between turns, so it does not need
        # incremental tokens; keep CodeBestie document requests non-streaming.
        document_streaming = (
            False if is_codebestie else
            str(os.getenv("TCR_PMHC_AGENT_STREAMING", "false")).strip().lower()
            not in {"0", "false", "no", "off"}
        )
        runtime_provider_config.update({
            "request_timeout_seconds": 0.0,
            "output_token_limit": 3200,
            "stream": document_streaming,
            "pause_callback": pause_callback,
            "cancel_callback": cancel_callback,
        })
    # Document extraction supplies a bounded evidence context and explicitly
    # disables external tools, but it still runs through the same Harness
    # session lifecycle as interactive Agent work.  This gives each evidence
    # pass durable phase events and resumable state without opening an
    # approval gate for every paper block.
    if not allow_runtime_tools:
        extraction_protocol = str(protocol or "auto").strip().lower()
        if extraction_protocol == "auto":
            # Bounded paper extraction defaults to Responses, matching the
            # user's stable Codex profile (wire_api=responses). Measured on
            # gpt-6-luna: Responses ~60s vs Chat Completions ~99s at high, and
            # Chat Completions + max exceeded the relay's 120s read window.
            extraction_protocol = str(
                os.getenv("TCR_PMHC_AGENT_EXTRACTION_PROTOCOL", "responses")
            ).strip().lower()
        if extraction_protocol not in {"auto", "responses", "chat_completions"}:
            extraction_protocol = "responses"
        extraction_reasoning = reasoning_effort
        effort_value = str(extraction_reasoning or "").strip().lower()
        if not effort_value or effort_value == "auto":
            # Unset/auto reasoning resolves to a bounded default. High keeps
            # extraction within the gateway window while still yielding good
            # structured JSON; override through the environment if needed.
            extraction_reasoning = os.getenv("TCR_PMHC_AGENT_EXTRACTION_REASONING", "high")
        elif effort_value in {"max", "xhigh"}:
            # Cap runaway reasoning for extraction. Measured on gpt-6-luna:
            # Chat Completions + max timed out at ~116s; Responses + max took
            # ~106s (too close to 120s). High completes in ~60-99s. Explicit
            # none/minimal/low/medium/high choices are preserved.
            extraction_reasoning = "high"
        try:
            # A compatible gateway may keep generating for longer than the
            # local UI request interval. Never interrupt a model request just
            # because it has been running for a fixed number of seconds;
            # explicit pause/stop callbacks remain the cooperative interrupt
            # path. Operators can still opt into a local deadline through the
            # environment when diagnosing a stalled service.
            default_timeout = "0"
            extraction_timeout = float(os.getenv("TCR_PMHC_AGENT_REQUEST_TIMEOUT_SECONDS", default_timeout))
        except (TypeError, ValueError):
            extraction_timeout = 0.0
        try:
            extraction_output_tokens = int(os.getenv("TCR_PMHC_AGENT_OUTPUT_TOKENS", "1800"))
        except (TypeError, ValueError):
            extraction_output_tokens = 1800
        runtime_provider_config.update({
            "protocol": extraction_protocol,
            "reasoning_effort": extraction_reasoning,
            # Zero disables the local wall-clock cutoff. The request remains
            # cancellable through the explicit pause/stop callbacks.
            "request_timeout_seconds": 0.0 if extraction_timeout <= 0 else min(extraction_timeout, 1800.0),
            "output_token_limit": max(1400, min(extraction_output_tokens, 6000)),
            # A single bounded JSON response is more reliable for this fixed
            # extraction task than a stream that can be left open by a relay.
            "stream": (
                False if str(provider_name or "").strip().lower() in {"codebestie", "code bestie"}
                else str(os.getenv("TCR_PMHC_AGENT_STREAMING", "false")).strip().lower()
                not in {"0", "false", "no", "off"}
            ),
            "pause_callback": pause_callback,
            "cancel_callback": cancel_callback,
        })
        run_id = str(run_id or create_run(
            task_type, mode, provider_name, model, instruction,
            data_profile=str(payload.get("data_profile") or ""),
            conversation_id=str(payload.get("conversation_id") or ""),
            skill_id=str(payload.get("skill_id") or "tcr-pmhc-workflow"),
            parent_run_id=str(payload.get("parent_run_id") or ""),
            phase="model",
        ))
        # Make the actual request envelope visible in the audit stream.  This
        # helps distinguish a slow provider from a locally oversized context
        # without persisting hidden model reasoning or the full paper twice.
        try:
            request_chars = len(json.dumps({
                "instruction": instruction,
                "session_context": payload,
            }, ensure_ascii=False, default=str))
        except Exception:
            request_chars = 0
        _emit_agent_event(progress_callback, {
            "stage": "model", "title": "准备模型请求",
            "detail": (
                f"请求上下文约 {request_chars:,} 字符；输出上限 {runtime_provider_config['output_token_limit']} tokens；"
                + ("无本地截止时间；仅在用户暂停或服务商返回时结束；" if not runtime_provider_config['request_timeout_seconds'] else
                   f"单次本地截止 {runtime_provider_config['request_timeout_seconds']:.0f} 秒；")
                + f"协议 {runtime_provider_config['protocol']}；"
                f"{'启用' if runtime_provider_config.get('stream') else '未启用'}流式响应；使用可恢复会话。"
            ),
            "status": "running", "run_id": run_id,
        })
        extraction_stage_label = str(payload.get("extraction_stage_label") or "肽字段提取").strip()
        extraction_stage_number = str(payload.get("extraction_stage_number") or "").strip()
        stage_prefix = f"阶段 {extraction_stage_number}：" if extraction_stage_number else ""
        _emit_agent_event(progress_callback, {
            "stage": "model", "title": f"{stage_prefix}{extraction_stage_label}",
            "detail": "通过 AgentRuntime 提交一次无工具结构化肽信息请求。",
            "status": "running", "run_id": run_id,
        })
    runtime_tool_schemas = [] if not allow_runtime_tools else tool_schemas_override
    result = runtime.run(
        instruction,
        conversation_id=str(payload.get("conversation_id") or ""),
        session_context=payload,
        skill_id=str(payload.get("skill_id") or "tcr-pmhc-workflow"),
        provider_config=runtime_provider_config,
        mode=mode,
        permission_mode="standard" if mode != "direct_write" else "direct_write",
        progress_callback=progress_callback,
        existing_run_id=str(run_id or existing_run_id or ""),
        tool_schemas_override=runtime_tool_schemas,
        document_mode=document_mode,
        defer_finish=bool(defer_finish),
    )
    run_id = str(result.get("run_id") or run_id or existing_run_id or "")
    if isinstance(result, dict) and not str(result.get("run_id") or "").strip():
        result["run_id"] = run_id
    if result.get("status") in {"awaiting_approval", "paused", "cancelled", "failed"}:
        return result
    result.setdefault("proposals", [])
    result.setdefault("label_suggestions", [])
    result.setdefault("score_suggestions", [])
    result.setdefault("conflicts", [])
    result.setdefault("needs_review", True)
    # Document extraction can use several bounded model passes under one
    # parent run.  Defer persistence until the caller has merged those pass
    # results so identical fields can share evidence and conflicting values
    # remain separate candidates.
    if not persist_result:
        return result
    _fill_missing_proposal_entities(result, payload)
    _fill_missing_label_entities(result, payload)
    result["proposal_ids"] = save_agent_proposals(result, run_id)
    label_ids, label_warnings = save_agent_label_suggestions(result, run_id, payload)
    result["label_assignment_ids"] = label_ids
    if label_warnings:
        result["label_persistence_warnings"] = label_warnings
    new_label_ids, new_label_warnings = save_agent_new_label_proposals(result, run_id, payload)
    result["new_label_proposal_ids"] = new_label_ids
    if new_label_warnings:
        result["new_label_persistence_warnings"] = new_label_warnings
    score_ids, score_warnings = save_agent_score_suggestions(result, run_id, payload)
    result["score_proposal_ids"] = score_ids
    if score_warnings:
        result["score_persistence_warnings"] = score_warnings
    if mode == "direct_write" and result["proposal_ids"]:
        raise PermissionError("直接写入必须在发布审核页面确认，Agent Runtime 不会绕过审批门")
    finish_run(run_id, "completed", result)
    _emit_agent_event(progress_callback, {
        "stage": "saving", "title": "候选已保存",
        "detail": f"字段提案 {len(result.get('proposal_ids', []))} 条；评分候选 {len(score_ids)} 条；等待人工审核",
        "status": "needs_review", "run_id": run_id,
    })
    result["execution_trace"] = result.get("execution_trace") or []
    return result

def _parse_execution_plan(text: str) -> dict[str, Any]:
    """Parse a model plan while preserving a readable fallback for gateways."""
    raw = str(text or "").strip()
    if len(raw) > 200000:
        raise ValueError("模型计划文本超过 200 KB 安全上限")
    candidates = [raw]
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if match:
        candidates.insert(0, match.group(0))
    for candidate in candidates:
        cleaned = candidate.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
        try:
            value = json.loads(cleaned)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("steps"), list):
            steps = []
            for index, step in enumerate(value["steps"], start=1):
                if isinstance(step, dict):
                    action = str(step.get("action") or step.get("task_type") or step.get("workflow") or "").strip()
                    if action not in PLAN_ACTIONS and action not in REVIEW_ACTIONS:
                        action = ""
                    steps.append({
                        "id": str(step.get("id") or index),
                        "title": str(step.get("title") or step.get("name") or f"步骤 {index}"),
                        "detail": str(step.get("detail") or step.get("description") or ""),
                        "action": action,
                        "arguments": step.get("arguments") if isinstance(step.get("arguments"), dict) else {},
                        "depends_on": step.get("depends_on") if isinstance(step.get("depends_on"), list) else [],
                        "inputs": step.get("inputs") if isinstance(step.get("inputs"), list) else [],
                        "outputs": step.get("outputs") if isinstance(step.get("outputs"), list) else [],
                        "requires_review": bool(step.get("requires_review", True)),
                    })
                elif str(step).strip():
                    steps.append({"id": str(index), "title": str(step).strip(), "detail": "", "action": "", "arguments": {}, "depends_on": [], "inputs": [], "outputs": [], "requires_review": True})
            return {
                "summary": str(value.get("summary") or value.get("understanding") or ""),
                "steps": steps,
                "evidence_requirements": value.get("evidence_requirements") if isinstance(value.get("evidence_requirements"), list) else [],
                "review_points": value.get("review_points") if isinstance(value.get("review_points"), list) else [],
                "risks": value.get("risks") if isinstance(value.get("risks"), list) else [],
            }
    lines = [line.strip(" -*\t") for line in raw.splitlines() if line.strip()]
    return {
        "summary": "模型返回了非结构化计划，已保留原文供确认。",
        "steps": [{"id": str(index), "title": line, "detail": "", "action": "", "arguments": {}, "depends_on": [], "inputs": [], "outputs": [], "requires_review": True} for index, line in enumerate(lines, start=1)],
        "evidence_requirements": [], "review_points": [], "risks": [], "raw_text": raw,
    }

def _read_plan_context() -> dict[str, Any]:
    """Read lightweight local metadata for planning without opening source content."""
    context: dict[str, Any] = {
        "master_data_available": DATA.exists(),
        "database_available": DB.exists(),
        "database_tables": [],
        "record_counts": {},
    }
    if not DB.exists():
        return context
    try:
        uri = f"file:{DB.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        context["database_tables"] = tables
        for table in ("observations", "imported_records", "candidate_observations", "studies", "literature_candidates", "agent_plans"):
            if table in tables:
                context["record_counts"][table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        conn.close()
    except (OSError, sqlite3.Error):
        context["metadata_error"] = "本地数据库元数据暂时不可读"
    return context

def _validate_execution_plan(plan: dict[str, Any]) -> None:
    """Reject malformed dependency graphs before a plan is persisted or run."""
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(steps, list) or not steps:
        raise ValueError("计划至少需要一个步骤")
    if len(steps) > 100:
        raise ValueError("计划步骤数超过安全上限（100）")

    keys: list[str] = []
    positions: dict[str, int] = {}
    graph: dict[str, list[str]] = {}
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"第 {index} 步格式无效")
        key = str(step.get("id") or "").strip()
        if not key:
            raise ValueError(f"第 {index} 步缺少唯一 ID")
        if key in graph:
            raise ValueError(f"计划步骤 ID 重复：{key}")
        action = str(step.get("action") or "").strip()
        if action and action not in PLAN_ACTIONS and action not in REVIEW_ACTIONS:
            raise ValueError(f"计划包含不支持的动作：{action}")
        arguments = step.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError(f"步骤 {key} 的 arguments 必须是对象")
        try:
            arguments_size = len(json.dumps(arguments, ensure_ascii=False, separators=(",", ":")))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"步骤 {key} 的 arguments 无法序列化") from exc
        if arguments_size > 65536:
            raise ValueError(f"步骤 {key} 的 arguments 超过 64 KB 安全上限")

        def inspect_shape(value: Any, depth: int = 0) -> None:
            if depth > 8:
                raise ValueError(f"步骤 {key} 的 arguments 嵌套超过 8 层")
            if isinstance(value, dict):
                for child in value.values():
                    inspect_shape(child, depth + 1)
            elif isinstance(value, list):
                if len(value) > 1000:
                    raise ValueError(f"步骤 {key} 的 arguments 数组超过 1000 项")
                for child in value:
                    inspect_shape(child, depth + 1)

        inspect_shape(arguments)
        for field in ("inputs", "outputs"):
            value = step.get(field, [])
            if not isinstance(value, list):
                raise ValueError(f"步骤 {key} 的 {field} 必须是数组")
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list) or any(not str(item).strip() for item in dependencies):
            raise ValueError(f"步骤 {key} 的依赖格式无效")
        normalized_dependencies = [str(item).strip() for item in dependencies]
        if len(normalized_dependencies) != len(set(normalized_dependencies)):
            raise ValueError(f"步骤 {key} 包含重复依赖")
        graph[key] = normalized_dependencies
        keys.append(key)
        positions[key] = index

    known = set(keys)
    for key, dependencies in graph.items():
        missing = [item for item in dependencies if item not in known]
        if missing:
            raise ValueError(f"步骤 {key} 引用了不存在的依赖：{', '.join(missing)}")
        if key in dependencies:
            raise ValueError(f"步骤 {key} 不能依赖自身")
        later = [item for item in dependencies if positions[item] > positions[key]]
        if later:
            raise ValueError(f"步骤 {key} 依赖后置步骤：{', '.join(later)}；请调整步骤顺序")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError(f"计划存在循环依赖，涉及步骤：{key}")
        if key in visited:
            return
        visiting.add(key)
        for dependency in graph[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in keys:
        visit(key)

def _is_model_timeout_error(error: Exception) -> bool:
    text = str(error or "").lower()
    return any(marker in text for marker in ("524", "origin_response_timeout", "timed out", "timeout"))

def _new_label_evidence_context(evidence: list[dict[str, Any]], max_chars: int = 12000) -> list[dict[str, Any]]:
    """Select compact purpose/method/result/discussion excerpts for one label pass."""
    section_words = (
        "abstract", "introduction", "background", "aim", "objective", "purpose", "method",
        "materials", "result", "discussion", "conclusion", "summary", "研究目的", "方法", "结果", "讨论",
    )
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for index, item in enumerate(evidence or []):
        if not isinstance(item, dict) or not str(item.get("quote") or "").strip():
            continue
        locator = str(item.get("locator") or "").lower()
        quote = str(item.get("quote") or "").lower()
        score = sum(2 for word in section_words if word in locator) + sum(1 for word in section_words if word in quote[:500])
        ranked.append((-score, index, item))
    ranked.sort(key=lambda value: (value[0], value[1]))
    selected: list[dict[str, Any]] = []
    used = 0
    for _score, _index, item in ranked:
        if used >= max_chars:
            break
        remaining = max_chars - used
        quote = str(item.get("quote") or "")[: min(2200, remaining)]
        if not quote.strip():
            continue
        selected.append({
            "evidence_id": str(item.get("evidence_id") or ""),
            "locator": str(item.get("locator") or ""),
            "quote": quote,
        })
        used += len(quote)
    return selected

def _active_label_catalog(max_chars: int = 18000) -> list[dict[str, Any]]:
    """Return a compact, explicit label directory for overlap decisions."""
    catalog: list[dict[str, Any]] = []
    used = 0
    for item in list_label_definitions(active_only=True):
        aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        row = {
            "label_key": str(item.get("label_key") or ""),
            "label_name": str(item.get("label_name") or ""),
            "group_key": str(item.get("group_key") or ""),
            "description": str(item.get("description") or "")[:320],
            "aliases": [str(value) for value in aliases[:8]],
        }
        size = len(json.dumps(row, ensure_ascii=False)) + 1
        if catalog and used + size > max_chars:
            break
        catalog.append(row)
        used += size
    return catalog

def _local_peptide_extraction(evidence: list[dict[str, Any]], study_id: str,
                              source_reference: str, run_id: str) -> dict[str, Any]:
    """Extract peptide records from saved paper evidence without a model call.

    This is intentionally evidence-first rather than generative. It catches
    explicit amino-acid strings and copies the nearby paper text into the
    candidate fields, so a slow or unavailable model cannot prevent a usable
    review queue from being created.
    """
    sequence_pattern = re.compile(r"(?<![A-Za-z])([ACDEFGHIKLMNPQRSTVWY]{8,30})(?![A-Za-z])")
    common_uppercase_words = {
        "PRESENTED", "IDENTIFIED", "CANONICAL", "NONCANONICAL", "PROTEOME", "SEQUENCE",
        "PEPTIDE", "PEPTIDES", "SUPPLEMENT", "SUPPLEMENTARY", "FIGURE", "NATURE",
        "COMMUNICATIONS", "MELANOMA", "PATIENT", "SAMPLE", "RESULTS", "METHODS",
        "EXPERIMENT", "VALIDATED", "CONFIRMED", "UNIQUE", "PROTEINS", "TRANSLATION",
        "TRANSCRIPT", "TRANSCRIPTS", "PROTEIN", "IMMUNOPEPTIDOMICS", "SPECTROMETRY",
        "MASS", "RIBO", "HUMAN", "TUMOR", "TUMOUR", "CANCER", "ARTICLE", "OPEN",
        # Headings and prose tokens that satisfy the amino-acid alphabet by
        # accident. They are not peptide identifiers when the surrounding
        # evidence is a paper section or sentence.
        "ANALYSIS", "ANALYSES", "EPIGENETIC", "TARGETING", "MANAGING", "PATIENTS",
        "REFERENCES", "ESTIMATE", "STEMCELL", "INTRODUCTION", "DISCUSSION",
        "CONCLUSION", "CONCLUSIONS", "ABSTRACT", "MATERIALS", "STATISTICAL",
        "SIGNIFICANT", "SIGNIFICANCE", "THERAPY", "THERAPEUTIC", "IMMUNE",
        "IMMUNITY", "ACTIVATED", "ACTIVATION", "FUNCTION", "FUNCTIONAL", "DATA",
        "DATABASE", "GENE", "GENES", "GENOMIC", "GENOME", "CANDIDATE",
        "OBSERVATION", "OBSERVATIONS", "SPECIFIC", "SPECIFICITY", "ASSOCIATED",
        "ASSOCIATION", "EXPRESSION", "EXPRESSED", "NORMAL", "CONTROL", "CONTROLS",
        "CELL", "CELLS", "TISSUE", "TISSUES", "CLINICAL", "MODEL", "MODELS",
        "FIG", "TABLE", "SUPPORTING", "ONLINE", "METHOD", "RESULT", "AUTHOR",
        "AUTHORS", "BACKGROUND", "PURPOSE", "FUNDING", "ACKNOWLEDGMENTS",
        "SUPPORT", "AVAILABLE", "ACCESS", "USING", "USED", "BASED", "INCLUDING",
        "INCLUDED", "SHARED", "KNOWN", "NOVEL", "SEVERAL", "TOTAL", "NUMBER",
        "NUMBERS", "VALUES", "VALUE", "WHEREAS", "WHICH", "THE", "AND", "FOR",
        "FROM", "WITH", "THIS", "THAT", "THOSE", "THESE", "WERE", "WAS", "ARE",
        "IS", "BE", "HAS", "HAVE", "HAD", "NOT", "BUT", "CAN", "MAY", "MIGHT",
        "THAN", "THEN", "ALSO", "MORE", "MOST", "OTHER", "SOME", "ALL", "OUR",
        "THEIR", "THEM", "THERE", "HERE", "INTO", "BETWEEN", "THROUGH", "WITHIN",
        "WITHOUT", "AFTER", "BEFORE", "DURING", "UNDER", "OVER", "UPON", "PER",
        "PRE", "POST", "IN", "ON", "OF", "TO", "BY", "AS", "AT", "OR", "AN",
        "A", "RNA", "DNA", "PCR", "QPCR", "PRIMER", "FORWARD", "REVERSE",
        "CARRIED", "CARRYING", "CERVICAL", "CONSTRUCT", "CONSTRUCTS", "DETERMINE",
        "DETERMINED", "DIMETHYL", "FINDINGS", "FRAGMENT", "FRAGMENTS", "INVASIVE",
        "PREDICTED", "PREDICTS", "PREPRINT", "SPLICING", "STRATEGY", "SYNTHETIC",
        "TARGETING", "TYPICALLY", "VALIDATED", "VERIFIED", "TRANSFER", "TRANSFERS",
        "PIMELIMIDATE", "APPLICHEM", "PLASMIDS", "FACSLYRIC", "SINGLETS", "GENSCRIPT",
        "NETMHCPAN", "SPECTRAL", "STANDARD", "INFLUENCE", "INSIGHTS", "HIGHLIGHTS",
    }
    nucleic_acid_markers = re.compile(
        r"\b(?:primer|primers|PCR|qPCR|RT-PCR|DNA|RNA|mRNA|cDNA|oligonucleotide|"
        r"forward|reverse|amplicon|nucleotide|base pair|\bbp\b|guide RNA|gRNA|"
        r"GenBank|plasmid|lentiCRISPR|Cas9)\b",
        re.IGNORECASE,
    )
    context_markers = re.compile(
        r"peptide|peptid|epitope|HLA|MHC|immunopept|mass spectrom|MS/MS|sequence|"
        r"肽|表位|抗原|结合|免疫原|非编码|non[- ]coding|ORF|lncRNA",
        re.IGNORECASE,
    )
    records: dict[str, dict[str, Any]] = {}
    for item in evidence or []:
        quote = str(item.get("quote") or "")
        if not quote.strip():
            continue
        evidence_id = str(item.get("evidence_id") or "").strip()
        locator = str(item.get("locator") or "").strip()
        for match in sequence_pattern.finditer(quote):
            sequence = match.group(1).upper()
            if sequence in common_uppercase_words or not _is_plausible_peptide_value(sequence, quote):
                continue
            if not any(residue in sequence for residue in "CFIKLMQVWY"):
                continue
            # Keep evidence local.  A long window around an all-caps method
            # word used to copy an entire section into unrelated records.
            start = max(0, match.start() - 260)
            end = min(len(quote), match.end() + 260)
            context = re.sub(r"\s+", " ", quote[start:end]).strip()
            # A/C/G/T/N-only strings are overwhelmingly primers, guide RNAs,
            # or other nucleotide constructs in paper methods. Require a
            # peptide-specific context before allowing them through.
            if re.fullmatch(r"[ACGTN]{8,30}", sequence) and nucleic_acid_markers.search(context):
                continue
            nearby = quote[max(0, match.start() - 180): min(len(quote), match.end() + 220)]
            structured_marker = re.search(
                r"\b(?:sequence|peptide|epitope|antigen|ligand|HLA|MHC)\b|"
                r"\b[ABC]\*\d{2}(?::\d{2})?\b|\bp\.[A-Z]\d+|"
                r"\b(?:mutat(?:ed|ion)|binder|restriction)\b",
                nearby, re.IGNORECASE,
            )
            if not context_markers.search(context) and not structured_marker:
                continue
            if not re.search(
                r"\b(?:sequence|peptide|epitope|antigen|ligand|HLA|MHC)\b|"
                r"\b[ABC]\*\d{2}(?::\d{2})?\b|\bp\.[A-Z]\d+|"
                r"\b(?:mutat(?:ed|ion)|binder|restriction)\b",
                nearby, re.IGNORECASE,
            ):
                continue
            record = records.setdefault(sequence, {"contexts": [], "evidence_ids": [], "locators": []})
            if context not in record["contexts"]:
                record["contexts"].append(context)
            if evidence_id and evidence_id not in record["evidence_ids"]:
                record["evidence_ids"].append(evidence_id)
            match_locator = f"{locator}; local sequence characters {match.start() + 1}-{match.end()}"
            if match_locator not in record["locators"]:
                record["locators"].append(match_locator)

    def first_sentence(text: str) -> str:
        compact = re.sub(r"\s+", " ", text).strip()
        sentences = re.split(r"(?<=[.!?。！？])\s+", compact)
        return next((sentence for sentence in sentences if sentence), compact)[:600]

    def classify(context: str) -> tuple[str, str]:
        signals = []
        if re.search(r"frameshift|移码|insertion[/ -]deletion.{0,50}frameshift", context, re.IGNORECASE):
            signals.append("frameshift_mutation")
        if re.search(r"point mutation|single[- ]nucleotide|\bSNV\b|missense|amino[- ]acid substitution|点突变|错义突变", context, re.IGNORECASE):
            signals.append("point_mutation")
        if re.search(r"phosphorylat|glycosylat|citrullinat|post[- ]translational|翻译后修饰", context, re.IGNORECASE):
            signals.append("protein_specific_modification")
        if re.search(r"non[- ]coding|noncoding|cryptic translation|alternative (?:open reading frame|ORF)|lncRNA|pseudogene|UTR|transposable element|非编码|隐匿阅读框", context, re.IGNORECASE):
            signals.append("noncoding_region_encoded")
        if re.search(r"canonical protein[- ]coding|canonical open reading frame|wild[- ]type protein[- ]coding|经典蛋白编码区|野生型蛋白编码区", context, re.IGNORECASE):
            signals.append("canonical_protein_derived")
        signals = list(dict.fromkeys(signals))
        if len(signals) == 1:
            return signals[0], "正文邻近片段明确支持该来源分类"
        if len(signals) > 1:
            return "unclassified", "邻近证据同时出现多个来源信号，保留为未分类"
        return "unclassified", "正文给出了肽序列，但没有足够明确的来源分类信号"

    def assays(context: str) -> tuple[str, str]:
        found = []
        mapping = (
            (r"parallel reaction monitoring|\bPRM\b|targeted MS", "靶向质谱/PRM"),
            (r"mass spectrometry|MS/MS|immunopeptidomics", "质谱/免疫肽组学"),
            (r"Ribo-Seq|ribosome profiling", "Ribo-Seq/核糖体测序"),
            (r"RNA-Seq|transcriptom", "RNA 测序/转录组"),
            (r"binding|HLA binder|MHC", "HLA/MHC 结合或呈递"),
            (r"immunogenic|T[- ]cell|PBMC|TIL", "免疫原性/T 细胞实验"),
        )
        for pattern, label in mapping:
            if re.search(pattern, context, re.IGNORECASE):
                found.append(label)
        return "、".join(dict.fromkeys(found)), "; ".join(dict.fromkeys(found))

    proposals: list[dict[str, Any]] = []
    for sequence, record in records.items():
        contexts = record["contexts"][:4]
        context = " ".join(contexts)
        evidence_ids = record["evidence_ids"][:20]
        locators = record["locators"][:4]
        if not evidence_ids or not locators:
            continue
        entity_id = stable_id("peptide_entity", f"{study_id}|{sequence}")
        provisional_class, classification_rationale = classify(context)
        assay, assay_method = assays(context)
        validated = bool(re.search(r"validated|confirmed|identified|detected|verified", context, re.IGNORECASE))
        confidence = "strong" if validated and assay else ("medium" if contexts else "weak")
        peptide_type = "非编码区来源肽" if provisional_class == "noncoding_region_encoded" else (
            "移码突变肽" if provisional_class == "frameshift_mutation" else
            "点突变肽" if provisional_class == "point_mutation" else
            "翻译后修饰肽" if provisional_class == "protein_specific_modification" else
            "经典蛋白来源肽" if provisional_class == "canonical_protein_derived" else "文中报告肽"
        )
        research_use = first_sentence(context)
        gene_match = re.search(r"(?:source )?gene\s+([A-Z][A-Z0-9-]{2,})", context)
        mhc_match = re.search(r"\bHLA[- ]?[A-Z](?:\*?\d{2}:?\d{2})\b", context, re.IGNORECASE)
        mutation_type = (
            "frameshift" if provisional_class == "frameshift_mutation" else
            "point mutation" if provisional_class == "point_mutation" else ""
        )
        noncoding_origin = next(
            (phrase for phrase in re.findall(
                r"(?:non[- ]coding(?: RNA| region)?|lncRNA|alternative ORF|cryptic translation|UTR|pseudogene|transposable element)",
                context, flags=re.IGNORECASE,
            )),
            "",
        )
        modification = next(
            (phrase for phrase in re.findall(
                r"(?:phosphorylat\w*|glycosylat\w*|citrullinat\w*|post[- ]translational(?: modification)?)",
                context, flags=re.IGNORECASE,
            )),
            "",
        )
        class_quote = next(
            (item for item in contexts if re.search(
                r"frameshift|point mutation|missense|phosphorylat|glycosylat|non[- ]coding|lncRNA|ORF|canonical protein|经典蛋白|非编码|移码|点突变",
                item, re.IGNORECASE,
            )),
            contexts[0],
        )[:800]
        field_values = (
            ("peptide", sequence),
            ("peptide_sequence", sequence),
            ("peptide_length", len(sequence)),
            ("peptide_type", peptide_type),
            ("research_use", research_use),
            ("study_purpose", research_use),
            ("information_confidence", confidence),
            ("source_gene", gene_match.group(1) if gene_match else ""),
            ("mhc_allele", mhc_match.group(0) if mhc_match else ""),
            ("mutation_type", mutation_type),
            ("noncoding_region", noncoding_origin),
            ("post_translational_modification", modification),
            ("provisional_class", provisional_class),
            ("classification_basis", "direct" if provisional_class != "unclassified" else "inferred"),
            ("classification_confidence", confidence if provisional_class != "unclassified" else "unknown"),
            ("classification_evidence_ids", evidence_ids),
            ("classification_locator", locators[0]),
            ("classification_quote", class_quote),
            ("classification_rationale", classification_rationale),
            ("original_origin_text", context[:1000]),
            ("assay", assay),
            ("assay_method", assay_method),
            ("experiment", research_use),
        )
        for field_name, value in field_values:
            if value in (None, "", []):
                continue
            rationale = "本地规则从肽序列附近的原文证据生成候选，需人工核对。"
            if field_name.startswith("classification") or field_name == "provisional_class":
                rationale = classification_rationale
            proposals.append({
                "entity_type": "peptide_observation",
                "entity_id": entity_id,
                "field_name": field_name,
                "proposed_value": value,
                "evidence_ids": evidence_ids,
                "locator": locators[0],
                "quote": class_quote if field_name.startswith("classification") else contexts[0][:800],
                "rationale": rationale,
                "uncertainty": "规则抽取结果，发布前需人工审核。",
            })
    output = _normalise_agent_output({
        "status": "candidate" if proposals else "needs_review",
        "proposals": proposals,
        "label_suggestions": [], "new_label_proposals": [], "score_suggestions": [],
        "conflicts": [] if proposals else [{"type": "no_explicit_peptide_sequence", "message": "正文中未识别到明确的氨基酸序列。"}],
        "needs_review": True, "run_id": run_id,
    })
    output["local_extraction"] = True
    output["model_used"] = False
    output["source_reference"] = source_reference
    output["message"] = (
        f"本地规则已识别 {len(records)} 条肽序列，生成 {len(proposals)} 条字段候选；等待人工核对。"
        if proposals else "本地规则未识别到明确肽序列；可检查论文是否把序列放在图片或不可复制表格中。"
    )
    return output

def _peptide_global_origin_context(evidence: list[dict[str, Any]], max_chars: int = 3000) -> str:
    """Select source-origin excerpts distributed across the full paper.

    This is a retrieval step, not a classifier. It makes evidence that is far
    from a peptide sequence available to the semantic Agent without sending
    the complete paper through the provider.
    """
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    section_terms = ("abstract", "introduction", "results", "methods", "discussion", "table", "figure", "supplement")
    for index, item in enumerate(evidence or []):
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "")
        if not quote.strip():
            continue
        marker_count = len(_PEPTIDE_ORIGIN_MARKERS.findall(quote))
        locator = str(item.get("locator") or "").lower()
        section_score = sum(2 for term in section_terms if term in locator)
        score = marker_count * 12 + section_score
        if marker_count:
            score += min(8, len(re.findall(r"\b(?:peptide|epitope|antigen|HLA|MHC|tumou?r|cancer)\b", quote, re.IGNORECASE)))
        ranked.append((score, -index, item))
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    selected: list[str] = []
    used = 0
    seen: set[str] = set()
    for score, _index, item in ranked:
        if score <= 0:
            break
        evidence_id = str(item.get("evidence_id") or "").strip()
        if not evidence_id or evidence_id in seen:
            continue
        excerpt = _peptide_evidence_excerpt(item, "", 720)
        if not excerpt:
            continue
        locator = str(item.get("locator") or "").strip()
        line = f"[{evidence_id}] {locator}: {excerpt}"
        if used + len(line) + 1 > max_chars:
            break
        selected.append(line)
        seen.add(evidence_id)
        used += len(line) + 1
    return "\n".join(selected)

def _stage_entity_evidence(evidence: list[dict[str, Any]],
                           proposals: list[dict[str, Any]],
                           max_chars: int = 5200) -> tuple[list[dict[str, Any]], str]:
    """Return a small evidence bundle for one later-stage peptide group.

    Identity extraction can use the paper context.  Context and experiment
    stages must still reconcile distant origin and assay passages, but sending
    every page for every peptide makes compatible relays spend their proxy
    window serialising duplicate text.  Rank direct sequence occurrences first,
    then retain a few origin/assay passages as cross-section context.
    """
    entities: list[tuple[str, str]] = []
    seen_entities: set[str] = set()
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        entity_id = str(proposal.get("entity_id") or "").strip()
        field = str(proposal.get("field_name") or "").strip()
        value = str(proposal.get("proposed_value") or "").strip()
        if not entity_id or entity_id in seen_entities:
            continue
        if field not in {"peptide", "peptide_sequence"} or not value:
            continue
        seen_entities.add(entity_id)
        entities.append((entity_id, re.sub(r"\s+", "", value).upper()))
    if not entities:
        return list(evidence), _peptide_global_origin_context(evidence, min(max_chars, 1800))

    ranked: list[tuple[int, int, dict[str, Any], str]] = []
    for index, item in enumerate(evidence):
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "")
        if not quote.strip():
            continue
        upper = quote.upper()
        locator = str(item.get("locator") or "").lower()
        direct_count = sum(1 for _entity_id, sequence in entities if sequence and sequence in upper)
        marker_count = len(_PEPTIDE_ORIGIN_MARKERS.findall(quote))
        section_score = sum(
            2 for term in ("abstract", "results", "methods", "discussion", "table", "figure", "supplement")
            if term in locator
        )
        score = direct_count * 100 + marker_count * 12 + section_score
        # Structure-preserving relational units carry every peptide row of a
        # table (including experiment-vs-control markers).  Rank them above
        # page fragments so later stages can still judge row-level binding.
        evidence_type = str(item.get("evidence_type") or "").strip().lower()
        if evidence_type.endswith(":table_relation") or "relational unit" in locator:
            score += 10000
        if score <= 0:
            continue
        excerpt_sequence = next(
            (sequence for _entity_id, sequence in entities if sequence and sequence in upper),
            "",
        )
        excerpt = _peptide_evidence_excerpt(item, excerpt_sequence, 900)
        if excerpt:
            ranked.append((score, -index, item, excerpt))
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)

    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    used = 0
    for _score, _index, item, excerpt in ranked:
        evidence_id = str(item.get("evidence_id") or "").strip()
        if not evidence_id or evidence_id in seen_ids:
            continue
        line = {
            "evidence_id": evidence_id,
            "locator": str(item.get("locator") or ""),
            "quote": excerpt,
        }
        line_chars = len(json.dumps(line, ensure_ascii=False, default=str))
        evidence_type = str(item.get("evidence_type") or "").strip().lower()
        is_relational = (
            evidence_type.endswith(":table_relation")
            or "relational unit" in str(item.get("locator") or "").lower()
        )
        if is_relational:
            # Relational units are seeded first and exempt from the budget:
            # they are already compact and are the key to correct attribution.
            selected.insert(0, line)
            seen_ids.add(evidence_id)
            used += line_chars
            continue
        if selected and used + line_chars > max_chars:
            continue
        selected.append(line)
        seen_ids.add(evidence_id)
        used += line_chars
        if used >= max_chars:
            break
    if not selected:
        selected = [
            {
                "evidence_id": str(item.get("evidence_id") or ""),
                "locator": str(item.get("locator") or ""),
                "quote": re.sub(r"\s+", " ", str(item.get("quote") or ""))[:900],
            }
            for item in evidence[:4]
            if isinstance(item, dict) and str(item.get("quote") or "").strip()
        ]
    global_context = _peptide_global_origin_context(evidence, min(max(1800, max_chars // 3), 2200))
    return selected, global_context
