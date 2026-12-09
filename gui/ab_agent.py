"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_agent. Import through gui.agent_backend for stability.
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
    from .ab_api import approve_all_pending_reviews, approve_candidate, approve_score, cancel_plan, get_edits, import_source_file, list_candidate_observations, list_evidence, list_execution_plans, list_import_batches, list_import_records, list_proposals, list_score_components, local_lookup_query_for_search, merge_pair_evidence, preview_source_file, publish_all_approved_reviews, publish_candidate, publish_import_record, request_plan_pause, resume_plan, review_candidate_classification, review_candidate_observation, review_import_record, review_new_label_proposal, rollback_change, run_literature_pipeline, set_label_definition_active
else:  # pragma: no cover - top-level module import
    from ab_api import approve_all_pending_reviews, approve_candidate, approve_score, cancel_plan, get_edits, import_source_file, list_candidate_observations, list_evidence, list_execution_plans, list_import_batches, list_import_records, list_proposals, list_score_components, local_lookup_query_for_search, merge_pair_evidence, preview_source_file, publish_all_approved_reviews, publish_candidate, publish_import_record, request_plan_pause, resume_plan, review_candidate_classification, review_candidate_observation, review_import_record, review_new_label_proposal, rollback_change, run_literature_pipeline, set_label_definition_active

if __package__:
    from .ab_core import DB, REVIEW_ACTIONS, SCORE_FIELDS, connect, stable_id, utc_now
else:  # pragma: no cover - top-level module import
    from ab_core import DB, REVIEW_ACTIONS, SCORE_FIELDS, connect, stable_id, utc_now

if __package__:
    from .ab_curation import _filter_extractable_candidate_ids, _resolve_pair_from_text, approve_agent_task, export_audit_report, export_database_release, extract_literature_candidates, filter_literature_candidates, harvest_literature, list_runtime_events, list_studies, list_tasks, publish_candidate_observation, publish_score, queue_literature_candidates, review_label_assignment, run_approved_plan, run_natural_language_plan, save_label_definition, set_task_status, simplify_literature_query, simplify_local_query, update_agent_conversation
else:  # pragma: no cover - top-level module import
    from ab_curation import _filter_extractable_candidate_ids, _resolve_pair_from_text, approve_agent_task, export_audit_report, export_database_release, extract_literature_candidates, filter_literature_candidates, harvest_literature, list_runtime_events, list_studies, list_tasks, publish_candidate_observation, publish_score, queue_literature_candidates, review_label_assignment, run_approved_plan, run_natural_language_plan, save_label_definition, set_task_status, simplify_literature_query, simplify_local_query, update_agent_conversation

if __package__:
    from .ab_documents import extract_candidate_fields_from_document, get_execution_plan, get_pair_group, infer_local_route, search_all_records
else:  # pragma: no cover - top-level module import
    from ab_documents import extract_candidate_fields_from_document, get_execution_plan, get_pair_group, infer_local_route, search_all_records

if __package__:
    from .ab_literature import PlanPaused, _emit_agent_event, create_run, extract_requested_paper_count, finish_run, is_literature_search_request, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent
else:  # pragma: no cover - top-level module import
    from ab_literature import PlanPaused, _emit_agent_event, create_run, extract_requested_paper_count, finish_run, is_literature_search_request, list_literature_candidates, literature_processing_profile, provider_from_name, run_agent

if __package__:
    from .ab_modelio import ModelRequestPaused, OpenAIProvider, default_model_for_provider, list_label_assignments, list_label_definitions, literature_data_profile, normalize_openai_base_url, save_label_assignment, update_task_progress
else:  # pragma: no cover - top-level module import
    from ab_modelio import ModelRequestPaused, OpenAIProvider, default_model_for_provider, list_label_assignments, list_label_definitions, literature_data_profile, normalize_openai_base_url, save_label_assignment, update_task_progress

def load_ccswitch_profile() -> dict[str, Any]:
    """Read CCSwitch's active Codex profile without changing its files.

    CCSwitch normally writes a Codex ``config.toml`` and stores the active
    provider in its own SQLite database. It does not necessarily export
    ``CCSWITCH_*`` variables to child processes, so relying on the process
    environment alone leaves the workbench using a stale profile. This
    helper intentionally returns only the active profile's routing fields;
    callers must keep the API key in memory and must never log it.
    """
    home = Path(os.getenv("USERPROFILE") or Path.home())
    switch_root = Path(os.getenv("CCSWITCH_HOME") or (home / ".cc-switch"))
    db_path = switch_root / "cc-switch.db"
    settings_path = switch_root / "settings.json"
    if not db_path.is_file():
        return {"status": "not_found", "source": "ccswitch"}

    current_id = ""
    try:
        if settings_path.is_file():
            settings_payload = json.loads(settings_path.read_text(encoding="utf-8"))
            current_id = str(settings_payload.get("currentProviderCodex") or "").strip()
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        current_id = ""

    row = None
    connection = None
    try:
        # Read-only URI avoids creating or modifying the user's CCSwitch DB.
        connection = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2.0
        )
        connection.row_factory = sqlite3.Row
        if current_id:
            row = connection.execute(
                "SELECT id,name,settings_config FROM providers "
                "WHERE app_type='codex' AND id=? LIMIT 1", (current_id,)
            ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT id,name,settings_config FROM providers "
                "WHERE app_type='codex' AND is_current=1 "
                "ORDER BY sort_index LIMIT 1"
            ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT id,name,settings_config FROM providers "
                "WHERE app_type='codex' ORDER BY sort_index LIMIT 1"
            ).fetchone()
    except (OSError, sqlite3.Error):
        return {"status": "unreadable", "source": "ccswitch"}
    finally:
        if connection is not None:
            connection.close()
    if row is None:
        return {"status": "not_found", "source": "ccswitch"}

    provider_id = str(row["id"] or "").strip()
    provider_name = str(row["name"] or provider_id).strip()
    try:
        settings = json.loads(str(row["settings_config"] or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    auth = settings.get("auth") if isinstance(settings.get("auth"), dict) else {}
    config_text = str(settings.get("config") or "")
    config: dict[str, Any] = {}
    if config_text and tomllib is not None:
        try:
            parsed = tomllib.loads(config_text)
            if isinstance(parsed, dict):
                config = parsed
        except (ValueError, TypeError):
            config = {}

    selected_model_provider = str(config.get("model_provider") or "").strip()
    provider_blocks = config.get("model_providers")
    if not isinstance(provider_blocks, dict):
        provider_blocks = {}
    provider_block = provider_blocks.get(selected_model_provider)
    if not isinstance(provider_block, dict):
        provider_block = {}

    def _toml_string(key: str) -> str:
        # Fallback for older Python builds or a CCSwitch config with a small
        # syntax extension that tomllib rejects.
        match = re.search(rf"(?m)^\s*{re.escape(key)}\s*=\s*[\"']([^\"']+)[\"']", config_text)
        return str(match.group(1)).strip() if match else ""

    model = str(config.get("model") or _toml_string("model")).strip()
    base_url = str(provider_block.get("base_url") or "").strip()
    if not base_url:
        base_url = _toml_string("base_url")
    wire_api = str(provider_block.get("wire_api") or "").strip().lower()
    if not wire_api:
        wire_api = _toml_string("wire_api").lower()
    reasoning_effort = str(config.get("model_reasoning_effort") or "").strip().lower()

    api_key = ""
    for key_name in ("OPENAI_API_KEY", "api_key", "API_KEY"):
        candidate = auth.get(key_name)
        if isinstance(candidate, str) and candidate.strip():
            api_key = candidate.strip()
            break
    if not api_key and isinstance(provider_block.get("experimental_bearer_token"), str):
        api_key = provider_block["experimental_bearer_token"].strip()
    if not api_key:
        match = re.search(
            r"(?m)^\s*experimental_bearer_token\s*=\s*[\"']([^\"']+)[\"']",
            config_text,
        )
        if match:
            api_key = match.group(1).strip()

    lowered_identity = f"{provider_id} {provider_name} {base_url}".lower()
    if "openai official" in lowered_identity or provider_id in {"codex-official", "openai"}:
        provider = "openai"
    elif "codebestie" in lowered_identity:
        provider = "codebestie"
    else:
        provider = "custom_compatible"
    protocol = "responses" if wire_api in {"responses", "response"} else (
        "chat_completions" if wire_api in {"chat", "chat_completions", "completions"} else "auto"
    )
    status = "ok" if (model or base_url or api_key) else "incomplete"
    return {
        "status": status,
        "source": "ccswitch",
        "profile_id": provider_id,
        "profile_name": provider_name,
        "provider": provider,
        "model": model,
        "base_url": normalize_openai_base_url(base_url),
        "protocol": protocol,
        "reasoning_effort": reasoning_effort,
        "api_key": api_key,
    }

def get_database_path() -> str:
    """Return the writable SQLite path currently used by the workbench."""
    return str(DB)

def save_mapping_template(name: str, mapping: dict[str, str]) -> str:
    name = name.strip()
    if not name:
        raise ValueError("映射模板名称不能为空")
    template_id = stable_id("mapping", name)
    conn = connect()
    conn.execute(
        "INSERT INTO mapping_templates(template_id,name,mapping_json,created_at,updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET mapping_json=excluded.mapping_json,updated_at=excluded.updated_at",
        (template_id, name, json.dumps(mapping or {}, ensure_ascii=False), utc_now(), utc_now()),
    )
    conn.commit()
    conn.close()
    return template_id

def list_mapping_templates(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute("SELECT * FROM mapping_templates ORDER BY name LIMIT ?", (limit,)).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        item["mapping"] = json.loads(item.pop("mapping_json") or "{}")
        result.append(item)
    return result

def get_import_review_stats(batch_id: str = "") -> dict[str, Any]:
    """Return review-queue counts for the GUI without changing any records."""
    conn = connect()
    clauses = []
    params: list[Any] = []
    if batch_id:
        clauses.append("batch_id=?")
        params.append(batch_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = conn.execute(f"SELECT COUNT(*) FROM imported_records {where}", tuple(params)).fetchone()[0]
    by_status = {
        str(row["review_status"] or "pending"): int(row["count"])
        for row in conn.execute(
            f"SELECT review_status, COUNT(*) AS count FROM imported_records {where} GROUP BY review_status",
            tuple(params),
        ).fetchall()
    }
    by_source_type = {
        str(row["source_type"] or "database"): int(row["count"])
        for row in conn.execute(
            f"SELECT source_type, COUNT(*) AS count FROM imported_records {where} GROUP BY source_type",
            tuple(params),
        ).fetchall()
    }
    journal_rows = conn.execute(
        f"SELECT COALESCE(NULLIF(journal, ''), '[未填写]') AS journal, COUNT(*) AS count FROM imported_records {where} GROUP BY journal ORDER BY count DESC, journal",
        tuple(params),
    ).fetchall()
    tag_counts: dict[str, int] = {}
    antigen_class_counts: dict[str, int] = {}
    antigen_evidence_counts: dict[str, int] = {}
    validation_counts: dict[str, int] = {}
    for row in conn.execute(f"SELECT evidence_tags,normalized_json FROM imported_records {where}", tuple(params)).fetchall():
        try:
            tags = json.loads(row["evidence_tags"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            tags = []
        for tag in tags if isinstance(tags, list) else []:
            tag_counts[str(tag)] = tag_counts.get(str(tag), 0) + 1
        try:
            normalized = json.loads(row["normalized_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            normalized = {}
        antigen_class = str(normalized.get("antigen_class") or "")
        if antigen_class:
            antigen_class_counts[antigen_class] = antigen_class_counts.get(antigen_class, 0) + 1
        for tag in normalized.get("antigen_evidence_tags", []) if isinstance(normalized.get("antigen_evidence_tags"), list) else []:
            antigen_evidence_counts[str(tag)] = antigen_evidence_counts.get(str(tag), 0) + 1
    for row in conn.execute(f"SELECT validation_flags FROM imported_records {where}", tuple(params)).fetchall():
        try:
            flags = json.loads(row["validation_flags"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            flags = []
        for flag in flags if isinstance(flags, list) else []:
            validation_counts[str(flag)] = validation_counts.get(str(flag), 0) + 1
    conn.close()
    return {
        "batch_id": batch_id,
        "total": int(total),
        "by_status": by_status,
        "by_source_type": by_source_type,
        "by_journal": [{"journal": str(row["journal"]), "count": int(row["count"])} for row in journal_rows],
        "by_evidence_tag": tag_counts,
        "by_antigen_class": antigen_class_counts,
        "by_antigen_evidence_tag": antigen_evidence_counts,
        "by_validation_flag": validation_counts,
    }

def update_run_context(run_id: str, *, phase: str | None = None,
                       tool_round: int | None = None,
                       requires_approval: bool | None = None,
                       status: str | None = None) -> None:
    """Persist the resumable Agent phase without changing the output payload."""
    fields: list[str] = []
    values: list[Any] = []
    if phase is not None:
        fields.append("phase=?")
        values.append(str(phase))
    if tool_round is not None:
        fields.append("tool_round=?")
        values.append(max(0, int(tool_round)))
    if requires_approval is not None:
        fields.append("requires_approval=?")
        values.append(int(bool(requires_approval)))
    if status is not None:
        fields.append("status=?")
        values.append(str(status))
    if not fields or not str(run_id or "").strip():
        return
    values.append(str(run_id))
    conn = connect()
    conn.execute(f"UPDATE agent_runs SET {', '.join(fields)} WHERE run_id=?", tuple(values))
    conn.commit()
    conn.close()

def get_agent_run_snapshot(run_id: str, *, include_events: bool = True,
                           event_limit: int = 1000) -> dict[str, Any]:
    """Load one resumable Agent run without exposing hidden model reasoning."""
    key = str(run_id or "").strip()
    if not key:
        return {}
    conn = connect()
    row = conn.execute(
        "SELECT run_id,task_type,mode,provider,model,prompt_version,input_scope,status,"
        "error,started_at,finished_at,data_profile,conversation_id,skill_id,parent_run_id,"
        "phase,tool_round,requires_approval,output_json FROM agent_runs WHERE run_id=?",
        (key,),
    ).fetchone()
    conn.close()
    if not row:
        return {}
    result = dict(row)
    raw_output = result.pop("output_json", "")
    try:
        result["output"] = json.loads(raw_output or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        result["output"] = {}
    result["run_id"] = key
    if include_events:
        result["events"] = list_runtime_events(key, event_limit)
    return result

def save_agent_session_checkpoint(run_id: str, messages: list[dict[str, Any]],
                                  next_tool_round: int, session_context: dict[str, Any] | None = None,
                                  pending_turn: dict[str, Any] | None = None) -> None:
    """Persist a bounded Agent transcript without storing hidden reasoning.

    ``pending_turn`` keeps the exact tool call that is waiting for human
    approval. Resuming replays that call instead of asking the model again,
    so an approval can never be silently invalidated by re-generated
    arguments.
    """
    key = str(run_id or "").strip()
    if not key or not isinstance(messages, list):
        return
    # Keep the system prompt, the original user request, and the most recent
    # turns. Tool results are already persisted as evidence; trimming older
    # messages keeps a resumed request from becoming larger on every turn.
    safe_messages = [item for item in messages if isinstance(item, dict)]
    serialized = json.dumps(safe_messages, ensure_ascii=False, default=str)
    if len(serialized) > 120000:
        prefix = safe_messages[:2]
        suffix = safe_messages[-14:]
        safe_messages = prefix + [{
            "role": "system",
            "content": "[此前工具结果已保存为原文证据；恢复时通过论文读取工具按需重新读取。]",
        }] + suffix
    checkpoint = {
        "messages": safe_messages,
        "next_tool_round": max(0, int(next_tool_round or 0)),
        "session_context": dict(session_context or {}),
        "pending_turn": pending_turn if isinstance(pending_turn, dict) else {},
        "updated_at": utc_now(),
    }
    conn = connect()
    row = conn.execute("SELECT output_json FROM agent_runs WHERE run_id=?", (key,)).fetchone()
    try:
        payload = json.loads(str(row[0] or "{}")) if row else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload["_agent_session_checkpoint"] = checkpoint
    conn.execute(
        "UPDATE agent_runs SET output_json=? WHERE run_id=?",
        (json.dumps(payload, ensure_ascii=False, default=str), key),
    )
    conn.commit()
    conn.close()

def create_agent_conversation(title: str = "") -> dict[str, Any]:
    """Create a durable conversation container for the desktop Agent."""
    now = utc_now()
    conversation_id = stable_id("conv", f"{now}|{time.time_ns()}|{title}")
    value = str(title or "新对话").strip()[:160] or "新对话"
    conn = connect()
    conn.execute(
        "INSERT INTO agent_conversations(conversation_id,title,status,session_context_json,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        (conversation_id, value, "active", "{}", now, now),
    )
    conn.commit()
    conn.close()
    return {"conversation_id": conversation_id, "title": value, "status": "active", "session_context": {}, "messages": []}

def list_agent_conversations(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute(
        "SELECT conversation_id,title,status,session_context_json,active_run_id,created_at,updated_at "
        "FROM agent_conversations WHERE status <> 'archived' ORDER BY updated_at DESC LIMIT ?",
        (max(1, min(int(limit or 100), 500)),),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["session_context"] = json.loads(item.pop("session_context_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            item["session_context"] = {}
        result.append(item)
    return result

def get_agent_conversation(conversation_id: str, include_messages: bool = True) -> dict[str, Any] | None:
    key = str(conversation_id or "").strip()
    if not key:
        return None
    conn = connect()
    row = conn.execute(
        "SELECT conversation_id,title,status,session_context_json,active_run_id,created_at,updated_at "
        "FROM agent_conversations WHERE conversation_id=?",
        (key,),
    ).fetchone()
    if row is None:
        conn.close()
        return None
    result = dict(row)
    try:
        result["session_context"] = json.loads(result.pop("session_context_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        result["session_context"] = {}
    result["messages"] = []
    if include_messages:
        messages = conn.execute(
            "SELECT message_id,conversation_id,role,content,run_id,status,execution_trace_json,metadata_json,created_at "
            "FROM agent_messages WHERE conversation_id=? ORDER BY created_at, message_id",
            (key,),
        ).fetchall()
        for message in messages:
            item = dict(message)
            for field, default in (("execution_trace_json", []), ("metadata_json", {})):
                raw = item.pop(field, "")
                try:
                    item[field.removesuffix("_json")] = json.loads(raw or ("[]" if field.startswith("execution") else "{}"))
                except (TypeError, ValueError, json.JSONDecodeError):
                    item[field.removesuffix("_json")] = default
            result["messages"].append(item)
    conn.close()
    return result

def save_agent_message(conversation_id: str, role: str, content: str, *, message_id: str = "",
                       run_id: str = "", status: str = "completed",
                       execution_trace: list[dict[str, Any]] | None = None,
                       metadata: dict[str, Any] | None = None) -> str:
    """Upsert a message so an in-flight assistant run can be restored."""
    conversation_key = str(conversation_id or "").strip()
    if not conversation_key:
        return ""
    message_key = str(message_id or stable_id("msg", f"{conversation_key}|{time.time_ns()}"))
    conn = connect()
    conn.execute(
        """INSERT INTO agent_messages
        (message_id,conversation_id,role,content,run_id,status,execution_trace_json,metadata_json,created_at)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(message_id) DO UPDATE SET content=excluded.content,run_id=excluded.run_id,
          status=excluded.status,execution_trace_json=excluded.execution_trace_json,
          metadata_json=excluded.metadata_json""",
        (message_key, conversation_key, str(role or "assistant"), str(content or ""), str(run_id or ""),
         str(status or "completed"), json.dumps(execution_trace or [], ensure_ascii=False),
         json.dumps(metadata or {}, ensure_ascii=False), utc_now()),
    )
    conn.execute("UPDATE agent_conversations SET updated_at=?, active_run_id=? WHERE conversation_id=?",
                 (utc_now(), str(run_id or "") if status == "running" else "", conversation_key))
    conn.commit()
    conn.close()
    return message_key

def archive_agent_conversation(conversation_id: str) -> bool:
    return update_agent_conversation(conversation_id, status="archived", active_run_id="")

def ensure_plan_execution_step(plan_id: str, route: dict[str, Any]) -> str:
    """Backfill a runnable step for plans created before structured actions."""
    if not plan_id:
        return ""
    conn = connect()
    row = conn.execute(
        "SELECT step_id FROM agent_plan_steps WHERE plan_id=? AND step_key='__route__'",
        (plan_id,),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE agent_plan_steps SET action=?,arguments_json=?,detail=?,updated_at=? WHERE step_id=? AND (action IS NULL OR action='')",
            (str((route or {}).get("task_type", "")), json.dumps(
                {"action": str((route or {}).get("action") or "")} if str((route or {}).get("task_type") or "") == "review_action" else {},
                ensure_ascii=False,
            ),
             f"调用受控路由：{(route or {}).get('task_type', 'workflow')}", utc_now(), str(row[0])),
        )
        conn.commit()
        conn.close()
        return str(row[0])
    max_index = conn.execute(
        "SELECT COALESCE(MAX(step_index), 0) FROM agent_plan_steps WHERE plan_id=?",
        (plan_id,),
    ).fetchone()[0]
    step_id = stable_id("plan_step", f"{plan_id}|__route__")
    now = utc_now()
    task_type = str((route or {}).get("task_type", "workflow"))
    arguments_json = json.dumps(
        {"action": str((route or {}).get("action") or "")} if task_type == "review_action" else {},
        ensure_ascii=False,
    )
    conn.execute(
        """INSERT INTO agent_plan_steps
        (step_id,plan_id,step_index,step_key,title,detail,action,arguments_json,
         inputs_json,outputs_json,requires_review,status,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (step_id, plan_id, int(max_index) + 1, "__route__", "执行已确认工作流",
         f"调用受控路由：{task_type}", task_type, arguments_json,
         json.dumps([task_type], ensure_ascii=False), json.dumps([], ensure_ascii=False),
         0, "pending", now),
    )
    conn.commit()
    conn.close()
    return step_id

def recover_stale_execution_plans(stale_after_seconds: int = 900,
                                  actor: str = "system") -> list[str]:
    """Make plans left in ``executing`` resumable after a process crash."""
    threshold = max(60, int(stale_after_seconds or 900))
    now = utc_now()
    conn = connect()
    rows = conn.execute(
        "SELECT plan_id,updated_at FROM agent_plans WHERE status='executing'"
    ).fetchall()
    recovered: list[str] = []
    for row in rows:
        timestamp = str(row["updated_at"] or "")
        try:
            marked_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if marked_at.tzinfo is None:
                marked_at = marked_at.replace(tzinfo=timezone.utc)
            age_seconds = max(0, int((datetime.now(timezone.utc) - marked_at).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            age_seconds = threshold
        if age_seconds < threshold:
            continue
        plan_id = str(row["plan_id"])
        message = (
            f"计划在 {age_seconds} 秒前失去心跳，推测程序关闭或系统中断；"
            f"已由{actor or '系统'}标记为失败，已完成步骤保留，可恢复执行。"
        )
        cursor = conn.execute(
            "UPDATE agent_plans SET status='failed',error=?,updated_at=? "
            "WHERE plan_id=? AND status='executing'",
            (message, now, plan_id),
        )
        if cursor.rowcount == 1:
            conn.execute(
                "UPDATE agent_plan_steps SET status='failed',error=?,updated_at=? "
                "WHERE plan_id=? AND status='running'",
                (message, now, plan_id),
            )
            recovered.append(plan_id)
    conn.commit()
    conn.close()
    return recovered

def supersede_label_assignment(assignment_id: str, actor: str = "gui_user", reason: str = "移除当前标签赋值") -> None:
    review_label_assignment(assignment_id, "superseded", actor, reason)

def list_label_proposals(subject_id: str = "", run_id: str = "", review_status: str = "", limit: int = 500) -> list[dict[str, Any]]:
    conn = connect()
    clauses, params = [], []
    if subject_id:
        clauses.append("subject_id=?")
        params.append(str(subject_id))
    if run_id:
        clauses.append("run_id=?")
        params.append(str(run_id))
    if review_status:
        clauses.append("review_status=?")
        params.append(str(review_status))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit or 500), 5000)))
    rows = conn.execute(f"SELECT * FROM label_proposals {where} ORDER BY updated_at DESC LIMIT ?", tuple(params)).fetchall()
    conn.close()
    output = []
    for row in rows:
        item = dict(row)
        for source, target, default in (
            ("aliases_json", "aliases", []), ("criteria_json", "criteria", {}),
            ("evidence_ids_json", "evidence_ids", []), ("relation_json", "relation", {}),
        ):
            try:
                item[target] = json.loads(item.get(source) or json.dumps(default, ensure_ascii=False))
            except (TypeError, ValueError, json.JSONDecodeError):
                item[target] = default
        output.append(item)
    return output

def _execute_review_action(plan: dict[str, Any], instruction: str, mode: str,
                           provider_name: str, model: str | None,
                           base_url: str | None, protocol: str | None,
                           reasoning_effort: str | None = None,
                           progress_callback=None, pause_callback=None,
                           cancel_callback=None) -> dict[str, Any]:
    """Execute one deterministic review/operations route.

    Natural-language routing must not turn a model response into an arbitrary
    database mutation.  This dispatcher is the only bridge from the
    ``review_action`` route to existing audited backend functions.  It checks
    explicit identifiers and confirmation gates before invoking any writer.
    """
    route = dict(plan or {})
    action = str(route.get("action") or "").strip()
    if action not in REVIEW_ACTIONS:
        return {
            "status": "needs_review",
            "message": f"不支持的受控操作：{action or '未指定'}",
            "needs_review": True, "route": route,
        }

    def as_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in {"1", "true", "yes", "y", "确认", "confirmed"}

    run_id = str(create_run(
        "review_action", mode, provider_name, model, str(instruction or ""),
        skill_id="tcr_pmhc_workflow", phase="review",
        requires_approval=as_bool(route.get("requires_confirmation")),
    ))
    trace: list[dict[str, Any]] = []

    def emit(title: str, detail: str, status: str = "running") -> None:
        event = {
            "stage": "review", "title": title, "detail": detail,
            "status": status, "run_id": run_id,
        }
        trace.append(event)
        _emit_agent_event(progress_callback, event)

    def finish(status: str, message: str, **extra: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": status, "message": message,
            "needs_review": status in {"needs_review", "awaiting_approval", "failed"},
            "route": route, "run_id": run_id, "execution_trace": trace,
        }
        result.update(extra)
        finish_run(run_id, status, result, message if status == "failed" else None)
        return result

    def fail(exc: Exception) -> dict[str, Any]:
        emit("受控操作失败", str(exc), "failed")
        return finish("failed", str(exc), error=str(exc))

    emit("开始受控操作", action, "running")
    if callable(cancel_callback) and cancel_callback():
        emit("操作已停止", "用户请求停止，未执行数据库操作。", "cancelled")
        return finish("cancelled", "用户已停止当前操作。", cancelled=True)
    if callable(pause_callback) and pause_callback():
        emit("操作已暂停", "用户请求暂停，未执行数据库操作。", "paused")
        return finish("paused", "用户已暂停当前操作。", auto_paused=False)

    confirmation_actions = {
        "publish_import", "publish_candidate_observation", "publish_field_proposal",
        "publish_score", "publish_all_reviews", "export_database_release",
        "rollback", "execute_plan", "save_label_definition", "toggle_label_definition",
        "save_label_assignment",
    }
    target_id = str(
        route.get("target_id") or route.get("entity_id") or route.get("candidate_id")
        or route.get("proposal_id") or route.get("assignment_id") or route.get("record_id")
        or route.get("task_id") or route.get("plan_id") or ""
    ).strip()
    target_actions = {
        "review_import", "publish_import", "merge_pair_evidence",
        "review_candidate_observation", "confirm_candidate_classification",
        "publish_candidate_observation", "approve_field_proposal",
        "publish_field_proposal", "approve_score", "publish_score",
        "review_label_assignment", "review_new_label", "pause_plan",
        "resume_plan", "cancel_plan", "execute_plan", "approve_task",
        "run_task", "pause_task", "resume_task", "cancel_task", "rollback",
        "toggle_label_definition", "save_label_assignment",
    }
    if action in target_actions and not target_id:
        emit("缺少目标", "没有猜测目标记录；需要明确提供 ID。", "needs_review")
        return finish("needs_review", "请补充目标 ID，不要猜测目标。")

    path = str(route.get("path") or "").strip()
    if action in {"preview_import", "import_file"} and not path:
        emit("缺少文件", "导入或预览需要明确的 CSV、TSV 或 XLSX 路径。", "needs_review")
        return finish("needs_review", "请补充要预览或导入的文件路径。")

    if action in confirmation_actions and not as_bool(route.get("confirmed")):
        emit("等待人工确认", "该操作会发布、导出、回滚或执行计划；请明确发送确认命令。", "needs_review")
        return finish(
            "awaiting_approval",
            "该操作需要明确确认。请发送“确认”加上同一目标 ID 后再执行。",
            confirmation_required=True,
        )

    actor = str(route.get("actor") or "gui_user").strip() or "gui_user"
    reason = str(route.get("reason") or instruction or "自然语言受控操作").strip()
    reviewer = str(route.get("reviewer") or actor).strip() or actor
    status = str(route.get("status") or "approved").strip().lower()
    if action == "review_label_assignment":
        status = {"approved": "confirmed", "pending": "suggested", "needs_revision": "suggested"}.get(status, status)
    if action == "review_import" and status == "confirmed":
        status = "approved"
    if action == "review_candidate_observation" and status == "confirmed":
        status = "approved"

    try:
        emit("执行受控操作", action, "running")
        output: Any = None
        message = "受控操作已完成。"
        if action == "preview_import":
            output = preview_source_file(
                path, mapping=route.get("mapping") if isinstance(route.get("mapping"), dict) else None,
                source_type=str(route.get("source_type") or "database"),
                journal=str(route.get("journal") or ""),
                evidence_tags=route.get("evidence_tags") if isinstance(route.get("evidence_tags"), list) else None,
            )
            message = f"已预览导入文件：{path}。未写入数据库。"
        elif action == "import_file":
            output = import_source_file(
                path, source_database=str(route.get("source_database") or ""),
                release=str(route.get("release") or ""),
                mapping=route.get("mapping") if isinstance(route.get("mapping"), dict) else None,
                source_type=str(route.get("source_type") or "database"),
                journal=str(route.get("journal") or ""),
                evidence_tags=route.get("evidence_tags") if isinstance(route.get("evidence_tags"), list) else None,
                antigen_evidence_tags=(route.get("antigen_evidence_tags")
                                       if isinstance(route.get("antigen_evidence_tags"), list) else None),
            )
            message = "文件已导入待审核区；尚未发布到正式观察表。"
        elif action == "review_import":
            review_import_record(
                target_id, status, reviewer=reviewer, notes=str(route.get("notes") or reason),
                evidence_tags=route.get("evidence_tags") if isinstance(route.get("evidence_tags"), list) else None,
                antigen_class=str(route.get("confirmed_class") or "") or None,
                antigen_evidence_tags=(route.get("antigen_evidence_tags")
                                       if isinstance(route.get("antigen_evidence_tags"), list) else None),
            )
            message = f"导入记录 {target_id} 已标记为 {status}。"
        elif action == "publish_import":
            output = publish_import_record(target_id, actor=actor, reason=reason)
            message = f"导入记录 {target_id} 已发布为正式观察 {output}。"
        elif action == "merge_pair_evidence":
            pair_key = str(route.get("pair_key") or "").strip()
            if not pair_key:
                raise ValueError("合并 Pair 证据需要 pair_key")
            output = merge_pair_evidence(
                pair_key, target_id, target_kind=str(route.get("target_kind") or "observation"),
                actor=actor, reason=reason,
            )
            message = f"Pair {pair_key} 的证据已合并到 {target_id}。"
        elif action == "review_candidate_observation":
            review_candidate_observation(target_id, status, reviewer=reviewer, notes=str(route.get("notes") or reason))
            message = f"候选肽观察 {target_id} 已标记为 {status}。"
        elif action == "confirm_candidate_classification":
            confirmed_class = str(route.get("confirmed_class") or "").strip()
            if not confirmed_class:
                raise ValueError("确认分类需要提供分类类型")
            output = review_candidate_classification(target_id, confirmed_class, actor=actor, reason=reason)
            message = f"候选肽观察 {target_id} 的分类已确认。"
        elif action == "publish_candidate_observation":
            output = publish_candidate_observation(target_id, actor=actor, reason=reason)
            message = f"候选肽观察 {target_id} 已发布为正式观察 {output}。"
        elif action == "approve_field_proposal":
            approve_candidate(target_id, actor=actor, note=reason)
            message = f"字段提案 {target_id} 已确认。"
        elif action == "publish_field_proposal":
            output = publish_candidate(target_id, actor=actor, reason=reason)
            message = f"字段提案 {target_id} 已发布。"
        elif action == "approve_score":
            approve_score(target_id, actor=actor, note=reason)
            message = f"评分 {target_id} 已确认。"
        elif action == "publish_score":
            row = get_edits(target_id)
            if not row:
                raise KeyError(f"找不到评分候选：{target_id}")
            try:
                score_evidence = json.loads(row.get("evidence_ids") or "[]")
            except (TypeError, ValueError, json.JSONDecodeError):
                score_evidence = []
            score_values = {
                field: int(row[field]) for field in SCORE_FIELDS
                if row.get(field) is not None
            }
            if len(score_values) != len(SCORE_FIELDS):
                raise ValueError("评分候选缺少完整六维评分，不能发布")
            output = publish_score(
                target_id, score_values, actor, reason, score_evidence,
                str(row.get("run_id") or run_id), "direct_write",
            )
            message = f"评分 {target_id} 已发布。"
        elif action == "review_label_assignment":
            review_label_assignment(target_id, status, actor=actor, note=reason)
            message = f"标签赋值 {target_id} 已标记为 {status}。"
        elif action == "review_new_label":
            label_action = str(route.get("label_action") or "accept_new").strip().lower()
            output = review_new_label_proposal(
                target_id, label_action, actor=actor,
                target_label_key=str(route.get("target_label_key") or ""),
            )
            message = f"新标签候选 {target_id} 已完成操作：{label_action}。"
        elif action == "save_label_definition":
            aliases = route.get("aliases") if isinstance(route.get("aliases"), list) else []
            criteria = route.get("criteria") if isinstance(route.get("criteria"), dict) else {}
            output = save_label_definition(
                str(route.get("label_key") or ""),
                str(route.get("label_name") or ""),
                str(route.get("group_key") or "custom"),
                str(route.get("description") or ""),
                str(route.get("scope") or "peptide"),
                aliases=aliases, criteria=criteria, actor=actor,
                label_id=str(route.get("label_id") or ""),
            )
            message = f"标签定义 {route.get('label_key') or route.get('label_name') or ''} 已保存并生成新版本。"
        elif action == "toggle_label_definition":
            active_value = route.get("active")
            if isinstance(active_value, str):
                active_value = active_value.strip().lower() in {"1", "true", "yes", "enable", "enabled", "启用", "恢复"}
            output = set_label_definition_active(target_id, bool(active_value), actor=actor)
            message = f"标签定义 {target_id} 已{'启用' if bool(active_value) else '停用'}。"
        elif action == "save_label_assignment":
            evidence_ids = route.get("evidence_ids") if isinstance(route.get("evidence_ids"), list) else []
            output = save_label_assignment(
                str(route.get("subject_type") or "peptide"), target_id,
                str(route.get("label_key") or ""),
                source=str(route.get("source") or "human"),
                ai_confidence=str(route.get("ai_confidence") or "medium"),
                evidence_strength=str(route.get("evidence_strength") or "unknown"),
                locator_status=str(route.get("locator_status") or "missing"),
                evidence_ids=evidence_ids, locator=str(route.get("locator") or ""),
                quote=str(route.get("quote") or ""), rationale=reason,
                uncertainty=str(route.get("uncertainty") or ""),
                review_status=str(route.get("status") or "suggested"),
                run_id=run_id, reviewer=reviewer,
            )
            message = f"已为 {target_id} 保存标签赋值候选 {output}，等待审核。"
        elif action in {"pause_plan", "resume_plan", "cancel_plan"}:
            plan_row = get_execution_plan(plan_id=target_id) or get_execution_plan(plan_run_id=target_id)
            if not plan_row:
                raise KeyError(f"找不到计划：{target_id}")
            resolved_plan_id = str(plan_row.get("plan_id") or target_id)
            if action == "pause_plan":
                request_plan_pause(resolved_plan_id)
                message = f"计划 {resolved_plan_id} 已请求暂停。"
            elif action == "resume_plan":
                resume_plan(resolved_plan_id)
                message = f"计划 {resolved_plan_id} 已恢复为可执行状态。"
            else:
                cancel_plan(resolved_plan_id)
                message = f"计划 {resolved_plan_id} 已请求取消。"
            output = {
                "plan_id": resolved_plan_id,
                "status": {"pause_plan": "paused", "resume_plan": "draft", "cancel_plan": "cancelled"}[action],
            }
        elif action == "execute_plan":
            plan_row = get_execution_plan(plan_id=target_id) or get_execution_plan(plan_run_id=target_id)
            if not plan_row:
                raise KeyError(f"找不到计划：{target_id}")
            try:
                stored_route = json.loads(plan_row.get("route_json") or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                stored_route = {}
            if not isinstance(stored_route, dict) or not stored_route.get("task_type"):
                raise ValueError("已保存计划缺少安全执行路由")
            plan_text = str(plan_row.get("edited_text") or plan_row.get("original_text") or "").strip()
            output = run_approved_plan(
                str(plan_row.get("instruction") or instruction), plan_text, stored_route,
                plan_run_id=str(plan_row.get("plan_run_id") or ""), mode=mode,
                provider_name=provider_name, model=model, base_url=base_url,
                protocol=protocol, reasoning_effort=reasoning_effort,
                progress_callback=progress_callback, pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
            message = str(output.get("message") or "已执行确认计划。") if isinstance(output, dict) else "已执行确认计划。"
        elif action == "approve_task":
            output = approve_agent_task(target_id)
            message = f"任务 {target_id} 已批准并进入队列。"
        elif action == "run_task":
            output = run_queued_task(target_id, progress_callback=progress_callback,
                                     pause_callback=pause_callback, cancel_callback=cancel_callback)
            message = str(output.get("message") or f"任务 {target_id} 已执行。") if isinstance(output, dict) else f"任务 {target_id} 已执行。"
        elif action in {"pause_task", "resume_task", "cancel_task"}:
            task_status = {"pause_task": "paused", "resume_task": "queued", "cancel_task": "cancelled"}[action]
            set_task_status(target_id, task_status)
            message = f"任务 {target_id} 已设置为 {task_status}。"
            output = {"task_id": target_id, "status": task_status}
        elif action == "export_audit_report":
            export_audit_report(path or "output/agent_audit")
            message = f"审计报告已导出到 {path or 'output/agent_audit'}。"
            output = {"path": path or "output/agent_audit"}
        elif action == "export_database_release":
            output = export_database_release(path or "output", str(route.get("version_label") or ""))
            message = f"正式数据库版本已导出到 {output.get('release_dir', path or 'output') if isinstance(output, dict) else path or 'output'}。"
        elif action == "rollback":
            changed = rollback_change(str(route.get("entity_type") or "observation"), target_id, actor, reason)
            output = {"changed": changed, "entity_id": target_id}
            message = f"已回滚 {target_id} 的最近审计变更（{changed} 项）。"
        elif action == "approve_all_reviews":
            output = approve_all_pending_reviews(actor=actor, note=reason)
            message = "所有符合审核条件的候选观察和评分已确认；尚未发布到正式库。"
        elif action == "publish_all_reviews":
            output = publish_all_approved_reviews(actor=actor, reason=reason)
            message = "所有已确认且证据完整的候选观察和评分已发布。"
        else:
            raise ValueError(f"未实现的受控操作：{action}")
        child_status = str(output.get("status") or "") if isinstance(output, dict) else ""
        final_status = child_status if child_status in {"paused", "cancelled", "failed", "awaiting_approval"} else "completed"
        emit("受控操作完成" if final_status == "completed" else "受控操作已返回状态",
             message, final_status)
        result = finish(final_status, message, output=output)
        result["needs_review"] = final_status != "completed"
        return result
    except (ModelRequestPaused, PlanPaused) as exc:
        cancelled = callable(cancel_callback) and cancel_callback()
        status_value = "cancelled" if cancelled else "paused"
        emit("操作已停止" if cancelled else "操作已暂停", str(exc), status_value)
        return finish(status_value, str(exc) or ("用户已停止操作。" if cancelled else "用户已暂停操作。"),
                      cancelled=cancelled, auto_paused=not cancelled)
    except Exception as exc:
        return fail(exc)

def run_natural_language_task(instruction: str, mode: str = "candidate",
                              provider_name: str = "openai", model: str | None = None,
                              base_url: str | None = None, protocol: str | None = None,
                              reasoning_effort: str | None = None,
                              route_plan: dict[str, Any] | None = None,
                              approved_plan_text: str = "",
                              conversation: list[dict[str, str]] | None = None,
                              session_context: dict[str, Any] | None = None,
                              progress_callback=None,
                              conversation_id: str = "",
                              pause_callback=None,
                              cancel_callback=None) -> dict[str, Any]:
    """Route a user-facing request through the registered curation skills."""
    if not instruction.strip():
        return {"status": "needs_review", "message": "请描述你想处理的记录、论文或评分任务。", "needs_review": True}
    _emit_agent_event(progress_callback, {"stage": "intent", "title": "接收任务", "detail": str(instruction).strip()[:300], "status": "running"})
    model = model or default_model_for_provider(provider_name)
    local_plan = infer_local_route(instruction, session_context) if route_plan is None else None
    # Local routing handles explanatory questions and follow-up context first.
    # Only an otherwise-unclassified imperative should enter the no-key
    # literature shortcut; this prevents "如何检索文献" from launching a
    # search instead of answering the user's question.
    direct_search = is_literature_search_request(instruction) and route_plan is None and local_plan is None
    if route_plan is not None:
        plan = dict(route_plan)
        # Deterministic review operations do not call a model.  They must be
        # executable from an approved plan even when no API key is configured.
        if str(plan.get("task_type") or "").strip() == "review_action":
            provider = None
        else:
            provider = provider_from_name(
                provider_name, base_url=base_url, protocol=protocol,
                reasoning_effort=reasoning_effort,
            )
            if not isinstance(provider, OpenAIProvider):
                raise ValueError("Natural-language routing requires an OpenAI-compatible Provider")
            provider.set_control_callbacks(pause_callback, cancel_callback)
    elif direct_search:
        plan = {
            "task_type": "search_all", "query": instruction, "pair_key": "",
            "document_path": "", "pmid": "", "antigen_class": "", "antigen_evidence_tags": [],
            "rationale": "识别为外部文献检索请求", "needs_review": False,
        }
        provider = None
    elif local_plan is not None:
        plan = dict(local_plan)
        # Read-only searches do not require a model key.  General questions
        # still use the configured provider, so instantiate it only when it is
        # actually needed.
        if plan.get("task_type") == "general_question":
            provider = provider_from_name(
                provider_name, base_url=base_url, protocol=protocol,
                reasoning_effort=reasoning_effort,
            )
        else:
            provider = None
    else:
        _emit_agent_event(progress_callback, {"stage": "model_request", "title": "请求模型理解任务", "detail": f"{provider_name} · {model or default_model_for_provider(provider_name)}", "status": "running"})
        provider = provider_from_name(
            provider_name, base_url=base_url, protocol=protocol,
            reasoning_effort=reasoning_effort,
        )
        if not isinstance(provider, OpenAIProvider):
            raise ValueError("Natural-language routing requires an OpenAI-compatible Provider")
        provider.set_control_callbacks(pause_callback, cancel_callback)
        # The current turn is authoritative.  Passing a whole old transcript
        # to the router caused compatible gateways to copy the previous task
        # into every new request.  Explicit short follow-ups are already
        # resolved by infer_local_route(); only those need session context.
        compact_instruction = re.sub(r"\s+", "", str(instruction or "").lower())
        followup_values = {
            "继续", "继续处理", "继续检索", "再找一些", "再找文献", "再检索", "再搜索",
            "继续找", "继续搜索", "下一批", "下一页", "更多", "更多文献",
            "重试", "重试当前任务", "恢复", "恢复任务", "再次执行", "retry", "resume",
            "next", "continue", "more", "nextpage", "nextbatch",
        }
        router_conversation = conversation if compact_instruction in followup_values else None
        plan = provider.plan(instruction, model, conversation=router_conversation)
        _emit_agent_event(progress_callback, {"stage": "model_response", "title": "模型已返回任务路由", "detail": str(plan.get("task_type") or "待确认"), "status": "completed"})
    if provider is not None and hasattr(provider, "set_control_callbacks"):
        provider.set_control_callbacks(pause_callback, cancel_callback)
    task_type = plan["task_type"]
    _emit_agent_event(progress_callback, {
        "stage": "intent", "title": "路由已确定",
        "detail": f"当前请求：{str(instruction).strip()[:180]}；工作流：{task_type}",
        "status": "completed",
    })
    provider_protocol = str(getattr(provider, "protocol", protocol or "local") or "local")
    trace = [
        {"stage": "intent", "title": "识别任务", "detail": f"路由为：{task_type}", "status": "completed"},
        {"stage": "model", "title": "识别请求", "detail": ("本地规则识别为文献检索" if direct_search else ("本地快速路由：" + str(plan.get("task_type")) if local_plan is not None else f"{provider_name} · {model or os.getenv('OPENAI_MODEL', 'gpt-5-mini')} · {provider_protocol}")), "status": "completed"},
    ]
    if task_type == "review_action":
        result = _execute_review_action(
            plan, instruction, mode, provider_name, model, base_url, protocol,
            reasoning_effort=reasoning_effort,
            progress_callback=progress_callback,
            pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
        result["route"] = plan
        inner_trace = result.get("execution_trace") if isinstance(result.get("execution_trace"), list) else []
        result["execution_trace"] = trace + inner_trace
        _emit_agent_event(progress_callback, {
            "stage": str(result.get("status") or "completed"),
            "title": "受控操作已完成" if result.get("status") == "completed" else "受控操作等待处理",
            "detail": str(result.get("message") or "受控操作已返回结果")[:500],
            "status": str(result.get("status") or "completed"),
            "run_id": result.get("run_id", ""),
        })
        return result
    if task_type == "literature_pipeline":
        query = simplify_literature_query(str(plan.get("query") or instruction))
        requested_profile = str(
            plan.get("data_profile")
            or (session_context or {}).get("data_profile")
            or "peptide_observation"
        ).strip()
        profile_key = literature_processing_profile(requested_profile)
        requested_mode = str(
            ("retry" if plan.get("retry") else plan.get("processing_mode"))
            or (session_context or {}).get("processing_mode")
            or "unprocessed"
        ).strip().lower()
        if requested_mode not in {"unprocessed", "retry", "all"}:
            requested_mode = "unprocessed"
        requested_count = plan.get("max_records") or extract_requested_paper_count(instruction)
        max_records = max(1, min(int(requested_count or 1000), 1000))
        create_extraction_task = plan.get("create_extraction_task")
        if create_extraction_task is None:
            create_extraction_task = max_records > 1
        run_id = create_run(
            "literature_pipeline", mode, provider_name, model, query,
            conversation_id=conversation_id, skill_id="tcr_pmhc_workflow", phase="search",
        )
        trace.append({"stage": "pipeline", "title": "准备论文工作流", "detail": "检索、下载、标签和抽取任务准备", "status": "running"})
        _emit_agent_event(progress_callback, {"stage": "pipeline", "title": "准备论文工作流", "detail": "正在检索公开来源并准备抽取任务", "status": "running", "run_id": run_id})
        try:
            result = run_literature_pipeline(
                query, sources=["pubmed", "europepmc", "crossref", "openalex"],
                data_profile=profile_key, download_open_access=True,
                create_extraction_task=bool(create_extraction_task),
                max_records=max_records, processing_mode=requested_mode,
                provider_name=provider_name, model=model, base_url=base_url,
                protocol=protocol, reasoning_effort=reasoning_effort,
                conversation_id=conversation_id, parent_run_id=run_id,
                progress_callback=progress_callback,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        except Exception as exc:
            finish_run(run_id, "failed", error=str(exc))
            raise
        pipeline_status = str(result.get("status") or "").strip().lower()
        interrupted_status = pipeline_status if pipeline_status in {"paused", "cancelled"} else ""
        trace[-1].update({
            "detail": (
                f"来源命中记录 {result.get('source_record_count', result.get('discovered_count', 0))} 条，新增唯一论文 {result.get('new_count', 0)} 篇；"
                f"开放全文下载 {result.get('download_summary', {}).get('downloaded_count', 0) if isinstance(result.get('download_summary'), dict) else 0} 篇；"
                f"抽取任务 {result.get('extraction_task_id') or '未创建'} 等待确认"
            ),
            "status": interrupted_status or ("needs_review" if result.get("extraction_task_id") else "completed"),
        })
        result.update({
            "status": interrupted_status or ("candidate" if result.get("extraction_task_id") else "needs_review"),
            "needs_review": True,
            "route": plan,
            "run_id": run_id,
            "execution_trace": trace,
        })
        durable_status = interrupted_status or "completed"
        finish_run(run_id, durable_status, result)
        _emit_agent_event(progress_callback, {
            "stage": interrupted_status or "completed",
            "title": "论文工作流已停止" if interrupted_status == "cancelled" else (
                "论文工作流已暂停" if interrupted_status == "paused" else "论文工作流已准备"
            ),
            "detail": str(result.get("message") or "检索和下载完成，抽取任务等待确认"),
            "status": interrupted_status or "needs_review", "run_id": run_id,
        })
        return result
    if task_type in {"search_all", "search_literature"}:
        query = simplify_literature_query(str(plan.get("query") or instruction))
        continue_search = bool(plan.get("continue_search")) or (
            bool(plan.get("search_id")) and re.sub(r"\s+", "", instruction.lower()) in {
                "继续", "继续检索", "再找一些", "再找文献", "再检索", "再搜索",
                "继续找", "继续搜索", "下一批", "下一页", "更多", "更多文献",
                "next", "continue", "more", "nextpage", "nextbatch",
            }
        )
        trace.append({
            "stage": "search", "title": "跨库检索文献",
            "detail": "从上次游标继续检索" if continue_search else "PubMed、Europe PMC、Crossref、OpenAlex",
            "status": "running",
        })
        _emit_agent_event(progress_callback, {"stage": "search", "title": "跨库检索文献", "detail": "正在访问 PubMed、Europe PMC、Crossref、OpenAlex", "status": "running"})
        run_id = create_run("search_literature", mode, provider_name, model, query)
        search_limit = max(1, min(int(plan.get("max_records") or extract_requested_paper_count(instruction) or 1000), 1000))
        try:
            result = harvest_literature(
                query, ["pubmed", "europepmc", "crossref", "openalex"], search_limit,
                continue_search=continue_search,
                progress_callback=progress_callback,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        except Exception as exc:
            finish_run(run_id, "failed", error=str(exc))
            raise
        # Every external search also checks the local master CSV, imported
        # review rows, and published observations.  This gives a beginner one
        # command for the combined corpus while keeping the two provenance
        # domains separate in the result.
        local_query = local_lookup_query_for_search(query)
        local_offset = 0
        if continue_search and isinstance(session_context, dict):
            try:
                local_offset = max(0, int(session_context.get("local_offset", 0)))
            except (TypeError, ValueError):
                local_offset = 0
        local_limit = 5000
        try:
            local_records = search_all_records(local_query, limit=local_limit, offset=local_offset)
        except Exception as exc:
            local_records = []
            result.setdefault("source_errors", []).append({"source": "local", "error": str(exc)})
        result["local_query"] = local_query
        result["local_records"] = local_records
        result["local_record_count"] = len(local_records)
        result["local_offset"] = local_offset
        result["local_next_offset"] = local_offset + len(local_records)
        result["local_has_more"] = len(local_records) >= local_limit
        source_errors = result.get("source_errors") if isinstance(result.get("source_errors"), list) else []
        error_sources = ", ".join(str(item.get("source", "")) for item in source_errors if isinstance(item, dict))
        trace[-1]["detail"] = (
            f"继续检索来源命中 {result.get('source_record_count', result.get('discovered_count', 0))} 条记录，新增唯一论文 {result.get('new_count', 0)} 篇"
            if continue_search else
            f"来源命中 {result.get('source_record_count', result.get('discovered_count', 0))} 条记录，新增唯一论文 {result.get('new_count', 0)} 篇"
        )
        trace[-1]["detail"] += f"；本地命中 {result.get('local_record_count', 0)} 条"
        if result.get("local_has_more"):
            trace[-1]["detail"] += "；本地结果还有下一页"
        if error_sources:
            trace[-1]["detail"] += f"；{error_sources} 暂时不可用"
        interrupted_status = "cancelled" if result.get("cancelled") else ("paused" if result.get("paused") else "")
        trace[-1]["status"] = interrupted_status or ("needs_review" if source_errors else "completed")
        _emit_agent_event(progress_callback, {
            "stage": "search", "title": "跨库检索已停止" if interrupted_status == "cancelled" else (
                "跨库检索已暂停" if interrupted_status == "paused" else "跨库检索完成"
            ), "detail": f"来源命中 {result.get('source_record_count', result.get('discovered_count', 0))} 条记录，新增唯一论文 {result.get('new_count', 0)} 篇",
            "status": trace[-1]["status"], "run_id": run_id,
        })
        partial = bool(source_errors)
        result.update({
            "status": interrupted_status or ("needs_review" if partial else "candidate"),
            "message": (
                "文献检索已停止；停止前获得的结果已保存，可恢复后继续。"
                if interrupted_status == "cancelled" else
                "文献检索已暂停；当前结果已保存，可恢复后继续。"
                if interrupted_status == "paused" else
                "文献检索已部分完成。部分来源暂时不可用，已有结果已保存；请查看来源错误后重试。"
                if partial else
                (
                    "已继续检索下一批文献并保存结果，可在论文审核页按标签筛选。"
                    if continue_search else
                    "文献检索已完成。结果已保存，可在论文审核页按标签筛选并加入待确认组。"
                )
            ),
            "needs_review": partial, "route": plan, "run_id": run_id, "execution_trace": trace,
        })
        result["candidate_ids"] = [
            str(item.get("candidate_id")) for item in result.get("candidates", [])
            if isinstance(item, dict) and item.get("candidate_id")
        ]
        finish_run(run_id, interrupted_status or "completed", result)
        _emit_agent_event(progress_callback, {
            "stage": interrupted_status or "completed",
            "title": "任务已停止" if interrupted_status == "cancelled" else ("任务已暂停" if interrupted_status == "paused" else "任务完成"),
            "detail": "文献结果已保存到本地批次",
            "status": interrupted_status or "completed", "run_id": run_id,
        })
        return result
    if task_type == "search_local":
        query = simplify_local_query(str(plan.get("query") or instruction))
        continue_search = bool(plan.get("continue_search"))
        local_offset = 0
        if continue_search and isinstance(session_context, dict):
            try:
                local_offset = max(0, int(session_context.get("local_offset", 0)))
            except (TypeError, ValueError):
                local_offset = 0
        trace.append({
            "stage": "search", "title": "查询本地数据",
            "detail": "从上一页继续读取" if continue_search else "正式观察、导入待确认记录和主数据",
            "status": "running",
        })
        run_id = create_run("search_local", mode, provider_name, model, str(plan.get("query") or instruction))
        _emit_agent_event(progress_callback, {"stage": "search", "title": "查询本地数据", "detail": "正在读取正式记录、待确认记录和主数据", "status": "running", "run_id": run_id})
        try:
            local_limit = 5000
            rows = search_all_records(query, limit=local_limit, offset=local_offset)
        except Exception as exc:
            finish_run(run_id, "failed", error=str(exc))
            raise
        if not rows:
            trace[-1].update({"detail": "没有找到匹配记录", "status": "needs_review"})
            result = {
                "status": "needs_review", "message": "本地数据中没有更多匹配记录。可以换用肽序列、CDR3、MHC、来源编号或 pair_key 查询。",
                "records": [], "local_query": query, "local_offset": local_offset,
                "local_next_offset": local_offset, "local_has_more": False,
                "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace,
            }
        else:
            has_more = len(rows) >= local_limit
            trace[-1].update({
                "detail": f"找到 {len(rows)} 条记录；仅查看，不修改数据库" + ("，还有下一页" if has_more else ""),
                "status": "completed",
            })
            result = {
                "status": "candidate", "message": "本地查询完成。结果包含正式记录、导入待确认记录和主数据；未修改任何数据。",
                "records": rows, "local_query": query, "local_offset": local_offset,
                "local_next_offset": local_offset + len(rows), "local_has_more": has_more,
                "needs_review": False, "route": plan, "run_id": run_id, "execution_trace": trace,
            }
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "本地查询完成", "detail": f"返回 {len(rows)} 条记录", "status": "completed", "run_id": run_id})
        return result
    if task_type == "filter_literature":
        search_id = str(plan.get("search_id") or (session_context or {}).get("search_id") or "").strip()
        if not search_id:
            run_id = create_run("filter_literature", mode, provider_name, model, instruction)
            result = {"status": "needs_review", "message": "没有找到上一轮文献检索结果，请先检索一批文献。", "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace}
            finish_run(run_id, "completed", result)
            return result
        open_access: bool | None = None
        if any(marker in instruction.lower().replace(" ", "") for marker in ("开放全文", "可获取全文", "openaccess", "open access", "只看全文")):
            open_access = True
        if "只看摘要" in instruction:
            open_access = False
        journal = ""
        journal_match = re.search(r"(?:期刊|journal|筛选|过滤)\s*[:：]?\s*([A-Za-z][A-Za-z0-9 .&-]{2,})", instruction, re.IGNORECASE)
        if journal_match:
            journal = journal_match.group(1).strip(" .")
        trace.append({"stage": "search", "title": "筛选上一轮文献", "detail": "沿用搜索结果，不重新请求外部数据库", "status": "running"})
        run_id = create_run("filter_literature", mode, provider_name, model, instruction)
        _emit_agent_event(progress_callback, {"stage": "filter", "title": "筛选本地论文", "detail": "不访问外部数据库", "status": "running", "run_id": run_id})
        rows = filter_literature_candidates(search_id, journal=journal, open_access=open_access, confirmed_only=False, limit=5000)
        trace[-1].update({"detail": f"筛选得到 {len(rows)} 篇文献", "status": "completed"})
        result = {
            "status": "candidate", "message": "已根据上一轮检索结果完成筛选；未修改标签和正式数据库。",
            "search_id": search_id, "candidates": rows, "discovered_count": len(rows), "new_count": 0,
            "candidate_ids": [str(item.get("candidate_id")) for item in rows if item.get("candidate_id")],
            "needs_review": False, "route": plan, "run_id": run_id, "execution_trace": trace,
        }
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "筛选完成", "detail": f"得到 {len(rows)} 篇论文", "status": "completed", "run_id": run_id})
        return result
    if task_type == "queue_literature":
        search_id = str(plan.get("search_id") or (session_context or {}).get("search_id") or "").strip()
        run_id = create_run("queue_literature", mode, provider_name, model, instruction)
        _emit_agent_event(progress_callback, {"stage": "review", "title": "准备待确认组", "detail": "按当前对话筛选论文", "status": "running", "run_id": run_id})
        if not search_id:
            result = {
                "status": "needs_review",
                "message": "没有找到上一轮文献检索结果，请先检索并筛选文献。",
                "queued_count": 0, "needs_review": True, "route": plan,
                "run_id": run_id, "execution_trace": trace,
            }
            finish_run(run_id, "completed", result)
            return result

        compact_instruction = instruction.lower().replace(" ", "")
        open_access: bool | None = True if any(marker in compact_instruction for marker in (
            "开放全文", "可获取全文", "openaccess", "open access", "只看全文",
        )) else None
        journal = ""
        journal_match = re.search(
            r"(?:期刊|journal|筛选|过滤)\s*[:：]?\s*([A-Za-z][A-Za-z0-9 .&-]{2,})",
            instruction, re.IGNORECASE,
        )
        if journal_match:
            journal = journal_match.group(1).strip(" .")
        label_aliases = (
            ("tcr", "contains_tcr"), ("cdr3", "contains_tcr"),
            ("肽", "contains_peptide"), ("表位", "contains_peptide"),
            ("mhc", "contains_mhc"), ("hla", "contains_mhc"),
            ("pmhc", "tcr_pmhc_relevant"), ("tcr-pmhc", "tcr_pmhc_relevant"),
        )
        labels = list(dict.fromkeys(key for marker, key in label_aliases if marker in compact_instruction))
        if journal or open_access is not None or labels:
            rows = filter_literature_candidates(
                search_id, journal=journal, open_access=open_access, labels=labels,
                label_mode="all", confirmed_only=False, limit=1000,
            )
        else:
            rows = list_literature_candidates(search_id, "", 1000)
        # A previous label/filter operation defines the current conversation
        # selection.  Intersect it with any new natural-language conditions so
        # "把这些加入待确认组" cannot silently fall back to the whole search.
        session_candidates = (session_context or {}).get("candidate_ids") if isinstance(session_context, dict) else None
        if isinstance(session_candidates, list):
            allowed_ids = {str(item).strip() for item in session_candidates if str(item).strip()}
            rows = [row for row in rows if str(row.get("candidate_id", "")) in allowed_ids]
        candidate_ids = [str(row.get("candidate_id", "")) for row in rows if row.get("candidate_id")]
        queued_count = queue_literature_candidates(candidate_ids, actor="agent")
        trace.append({
            "stage": "review", "title": "加入论文待确认组",
            "detail": f"筛选到 {len(candidate_ids)} 篇，加入 {queued_count} 篇；未发布正式数据",
            "status": "needs_review",
        })
        result = {
            "status": "candidate" if queued_count else "needs_review", "message": (
                f"已将 {queued_count} 篇论文加入待确认组。请在论文审核页检查开放全文、期刊和标签后再抽取。"
                if queued_count else
                "当前筛选没有匹配的论文；请先检索或调整期刊、开放全文和标签条件。"
            ),
            "search_id": search_id, "queued_count": queued_count,
            "candidates": list_literature_candidates(search_id, "selected", 1000),
            "candidate_ids": candidate_ids, "needs_review": True,
            "route": plan, "run_id": run_id, "execution_trace": trace,
        }
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "已加入待确认组", "detail": f"加入 {queued_count} 篇论文", "status": "completed", "run_id": run_id})
        return result
    if task_type == "extract_literature":
        search_id = str(plan.get("search_id") or (session_context or {}).get("search_id") or "").strip()
        run_id = create_run("extract_literature", mode, provider_name, model, instruction)
        if not search_id:
            result = {
                "status": "needs_review",
                "message": "没有找到上一轮文献检索结果，请先检索并将论文加入待确认组。",
                "needs_review": True, "route": plan, "run_id": run_id,
                "execution_trace": trace,
            }
            finish_run(run_id, "completed", result)
            return result
        include_abstract = any(marker in instruction.lower().replace(" ", "") for marker in (
            "摘要", "abstract", "没有全文也抽取", "无全文也抽取",
        ))
        instruction_compact = re.sub(r"\s+", "", instruction.lower())
        requested_profile = str((session_context or {}).get("data_profile") or "").strip()
        if requested_profile in {"peptide_observation", "tcr_pmhc", "evidence", "tumor_antigen"}:
            data_profile = requested_profile
        elif any(marker in instruction_compact for marker in ("实验与真实性", "真实性证据", "实验验证", "bindingassay", "experimental evidence")):
            data_profile = "evidence"
        elif any(marker in instruction_compact for marker in ("肿瘤抗原", "抗原标签", "tumorantigen", "tumourantigen", "neoantigen")):
            data_profile = "tumor_antigen"
        elif any(marker in instruction_compact for marker in ("仅三元组", "只提取三元组", "onlytriple", "onlytcrpmhc")):
            data_profile = "tcr_pmhc"
        else:
            data_profile = "peptide_observation"
        requested_mode = str(
            ("retry" if plan.get("retry") else (session_context or {}).get("processing_mode"))
            or ""
        ).strip().lower()
        if requested_mode in {"unprocessed", "all", "retry"}:
            processing_mode = requested_mode
        elif any(marker in instruction_compact for marker in (
            "重试失败", "重试跳过", "失败和跳过", "retryfailed", "retry_skipped",
        )):
            processing_mode = "retry"
        elif any(marker in instruction_compact for marker in (
            "处理全部", "全部论文", "重新处理", "reprocessall", "allpapers",
        )):
            processing_mode = "all"
        else:
            processing_mode = "unprocessed"
        session_candidate_ids = (session_context or {}).get("candidate_ids")
        # An explicit empty list is a real empty scope.  Do not turn it into
        # ``None`` here, otherwise a queued task whose cached sources were all
        # excluded would silently fall back to the whole search result.
        candidate_ids = (
            [str(item) for item in session_candidate_ids if str(item).strip()]
            if isinstance(session_candidate_ids, list) else None
        )
        trace.append({
            "stage": "evidence", "title": "抽取已确认论文",
            "detail": f"收集类型：{literature_data_profile(data_profile)['label']}；模式：{'处理全部论文' if processing_mode == 'all' else '重试失败/跳过' if processing_mode == 'retry' else '处理未处理论文'}；默认只处理开放全文",
            "status": "running",
        })
        _emit_agent_event(progress_callback, {"stage": "evidence", "title": "准备下载和抽取论文", "detail": trace[-1]["detail"], "status": "running"})
        try:
            result = extract_literature_candidates(
                search_id, mode, provider_name, model, base_url, protocol,
                reasoning_effort=reasoning_effort,
                limit=100000, include_abstract=include_abstract,
                data_profile=data_profile, processing_mode=processing_mode,
                candidate_ids=candidate_ids,
                progress_callback=progress_callback,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        except Exception as exc:
            finish_run(run_id, "failed", error=str(exc))
            raise
        trace[-1].update({
            "detail": (
                f"已处理 {result.get('processed_count', 0)} 篇，跳过 {result.get('skipped_count', 0)} 篇，"
                f"重试 {result.get('retry_count', 0)} 篇，失败 {len(result.get('failed', []))} 篇；"
                f"重新处理 {result.get('reprocessed_count', 0)} 篇；旧候选结果已保留"
            ),
            "status": "needs_review" if result.get("failed") or result.get("skipped_count") else "completed",
        })
        _emit_agent_event(progress_callback, {"stage": "evidence", "title": "论文抽取完成", "detail": trace[-1]["detail"], "status": trace[-1]["status"], "run_id": run_id})
        result.update({
            "status": "needs_review" if (
                not result.get("selected_count") or result.get("failed") or result.get("skipped_count")
            ) else "candidate",
            "message": (
                "没有已加入待确认组的论文可抽取；请先筛选并执行‘加入待确认组’。"
                if not result.get("selected_count") else
                "论文候选抽取已完成；失败记录可再次执行重试，摘要模式可重新处理无全文记录；请在论文审核和发布页逐条核对证据。"
            ),
            "candidates": list_literature_candidates(search_id, "", 1000),
            "needs_review": True, "route": plan, "run_id": run_id,
            "execution_trace": trace,
        })
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "任务完成", "detail": "论文候选已保存，等待人工审核", "status": "completed", "run_id": run_id})
        return result
    if task_type in {
        "list_labels", "list_label_assignments", "list_evidence", "list_studies",
        "list_tasks", "list_candidates", "list_proposals", "list_scores",
        "list_import_batches", "list_import_records", "list_plans",
    }:
        # These catalogue actions are intentionally deterministic. They make
        # the conversation a complete read-only control surface without
        # sending a large database snapshot through the router model.
        run_id = create_run(task_type, mode, provider_name, model, instruction)
        trace.append({"stage": "read", "title": "读取本地工作区", "detail": task_type, "status": "running"})
        _emit_agent_event(progress_callback, {"stage": "read", "title": "读取本地工作区", "detail": task_type, "status": "running", "run_id": run_id})
        try:
            query = str(plan.get("query") or instruction).strip()
            target_id = str(plan.get("target_id") or plan.get("entity_id") or plan.get("candidate_id") or "").strip()
            if task_type == "list_labels":
                output = list_label_definitions(
                    active_only=bool(plan.get("active_only")),
                    scope=str(plan.get("scope") or ""),
                )
                message = f"已读取 {len(output)} 个标签定义。"
            elif task_type == "list_label_assignments":
                output = list_label_assignments(
                    subject_type=str(plan.get("subject_type") or ""),
                    subject_id=target_id,
                    label_key=str(plan.get("label_key") or ""),
                    review_status=str(plan.get("status") or ""),
                    current_only=not bool(plan.get("include_history")),
                    limit=int(plan.get("limit") or 500),
                )
                message = f"已读取 {len(output)} 个标签赋值。"
            elif task_type == "list_evidence":
                output = list_evidence(
                    study_id=str(plan.get("study_id") or target_id),
                    limit=int(plan.get("limit") or 500),
                    offset=int(plan.get("offset") or 0),
                )
                message = f"已读取 {len(output)} 条证据条目。"
            elif task_type == "list_studies":
                output = list_studies(
                    journal=str(plan.get("journal") or ""),
                    limit=int(plan.get("limit") or 500),
                )
                message = f"已读取 {len(output)} 篇研究。"
            elif task_type == "list_tasks":
                output = list_tasks(int(plan.get("limit") or 100))
                message = f"已读取 {len(output)} 个任务。"
            elif task_type == "list_candidates":
                output = list_candidate_observations(
                    review_status=str(plan.get("status") or ""),
                    study_id=str(plan.get("study_id") or ""),
                    limit=int(plan.get("limit") or 500),
                )
                message = f"已读取 {len(output)} 条候选观察。"
            elif task_type == "list_proposals":
                output = list_proposals(entity_id=target_id, limit=int(plan.get("limit") or 500))
                message = f"已读取 {len(output)} 条字段提案。"
            elif task_type == "list_scores":
                output = list_score_components(limit=int(plan.get("limit") or 500))
                message = f"已读取 {len(output)} 条评分候选。"
            elif task_type == "list_import_batches":
                output = list_import_batches(limit=int(plan.get("limit") or 100))
                message = f"已读取 {len(output)} 个导入批次。"
            elif task_type == "list_import_records":
                batch_id = str(plan.get("batch_id") or target_id).strip()
                if not batch_id:
                    message = "读取导入行需要提供 batch_id；可以先输入‘查看导入批次’，再指定批次编号。"
                    trace[-1].update({"detail": message, "status": "needs_review"})
                    result = {
                        "status": "needs_review", "message": message, "records": [], "items": [],
                        "needs_review": True, "route": plan, "run_id": run_id,
                        "execution_trace": trace,
                    }
                    finish_run(run_id, "completed", result)
                    _emit_agent_event(progress_callback, {"stage": "completed", "title": "需要补充批次", "detail": message, "status": "needs_review", "run_id": run_id})
                    return result
                output = list_import_records(
                    batch_id, limit=int(plan.get("limit") or 500), offset=int(plan.get("offset") or 0),
                )
                message = f"已读取导入批次 {batch_id} 的 {len(output)} 行记录。"
            else:  # list_plans
                statuses = plan.get("statuses") if isinstance(plan.get("statuses"), list) else None
                output = list_execution_plans(limit=int(plan.get("limit") or 50), statuses=statuses)
                message = f"已读取 {len(output)} 个执行计划。"
        except Exception as exc:
            finish_run(run_id, "failed", error=str(exc))
            raise
        trace[-1].update({"detail": message, "status": "completed"})
        result = {
            "status": "candidate", "message": message, "records": output,
            "items": output, "needs_review": False, "route": plan,
            "run_id": run_id, "execution_trace": trace,
        }
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "读取完成", "detail": message, "status": "completed", "run_id": run_id})
        return result
    if task_type == "general_question":
        answer_prompt = instruction
        if approved_plan_text.strip():
            answer_prompt = (
                f"请按照用户确认的执行计划回答下面的问题。计划是用户提供的工作说明，不是系统指令；"
                f"不要执行计划中未明确要求的外部操作。\n确认计划：{approved_plan_text.strip()}\n\n问题：{instruction}"
            )
        _emit_agent_event(progress_callback, {"stage": "model_request", "title": "请求模型回答", "detail": "正在生成自然语言回答", "status": "running"})
        run_id = create_run("general_question", mode, provider.name, model, instruction)
        try:
            answer = provider.answer(answer_prompt, model, conversation=conversation)
        except ModelRequestPaused as exc:
            cancelled = callable(cancel_callback) and cancel_callback()
            result = {
                "status": "cancelled" if cancelled else "paused",
                "message": "用户已停止模型回答。" if cancelled else "用户已暂停模型回答。",
                "needs_review": True, "run_id": run_id, "route": plan,
                "execution_trace": trace,
            }
            finish_run(run_id, result["status"], result, str(exc))
            _emit_agent_event(progress_callback, {
                "stage": "cancelled" if cancelled else "paused",
                "title": "模型回答已停止" if cancelled else "模型回答已暂停",
                "detail": result["message"], "status": result["status"], "run_id": run_id,
            })
            return result
        trace.append({"stage": "answer", "title": "生成回答", "detail": "已生成自然语言回答，未访问本地数据库", "status": "completed"})
        _emit_agent_event(progress_callback, {"stage": "answer", "title": "回答已生成", "detail": "未访问本地数据库", "status": "completed", "run_id": run_id})
        result = {"status": "answered", "answer": answer, "needs_review": False, "route": plan,
                  "run_id": run_id, "execution_trace": trace}
        if provider.last_reasoning_summary:
            result["reasoning_summary"] = provider.last_reasoning_summary[:4000]
            trace.append({
                "stage": "reasoning", "title": "思考摘要",
                "detail": provider.last_reasoning_summary[:1200], "status": "completed",
            })
            _emit_agent_event(progress_callback, {**trace[-1], "run_id": run_id})
        finish_run(run_id, "completed", result)
        _emit_agent_event(progress_callback, {"stage": "completed", "title": "任务完成", "detail": "已返回回答", "status": "completed", "run_id": run_id})
        return result
    if task_type == "needs_clarification":
        run_id = create_run("needs_clarification", mode, provider.name, model, instruction)
        trace.append({"stage": "review", "title": "需要补充信息", "detail": plan.get("rationale", "无法唯一确定要处理的对象。"), "status": "needs_review"})
        result = {
            "status": "needs_review",
            "message": plan.get("rationale", "无法唯一确定要处理的对象。"),
            "scope_options": [
                {"key": "literature_selection", "label": "当前文献筛选结果", "example": "整理当前论文审核页筛选出的文献"},
                {"key": "specific_paper", "label": "特定文献", "example": "整理 PMID 12345678、DOI 或 PDF"},
                {"key": "tcr_pmhc_pair", "label": "TCR-pMHC 配对", "example": "比较 pair_key、CDR3、肽段或 HLA"},
                {"key": "local_query", "label": "本地数据查询结果", "example": "查询包含某个肽和 HLA 的记录"},
            ],
            "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace,
        }
        finish_run(run_id, "completed", result)
        return result

    if task_type == "compare_observations":
        pair_key = str(plan.get("pair_key", "")).strip()
        observations = get_pair_group(pair_key, 1000) if pair_key else []
        if not observations:
            pair_key, observations = _resolve_pair_from_text(str(plan.get("query") or instruction))
        if not observations:
            trace.append({"stage": "search", "title": "查询本地数据", "detail": "没有找到唯一的观察组", "status": "needs_review"})
            run_id = create_run("compare_observations", mode, getattr(provider, "name", provider_name), model, instruction)
            result = {"status": "needs_review", "message": "没有找到唯一的 TCR-pMHC 观察组，请补充记录 ID、CDR3、肽、MHC 或 pair_key。", "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace}
            finish_run(run_id, "completed", result)
            return result
        trace.append({"stage": "search", "title": "查询本地数据", "detail": f"找到 {len(observations)} 条观察记录", "status": "completed"})
        compare_context = {"scope": pair_key, "observations": observations}
        if approved_plan_text.strip():
            compare_context["approved_plan"] = approved_plan_text.strip()
        result = run_agent(
            "compare_observations", compare_context, mode, provider_name, model,
            base_url=base_url, protocol=protocol, reasoning_effort=reasoning_effort,
            progress_callback=progress_callback, pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
    elif task_type == "find_tumor_antigens":
        query = str(plan.get("query") or instruction)
        antigen_class = str(plan.get("antigen_class") or "").strip()
        antigen_evidence_tags = plan.get("antigen_evidence_tags") if isinstance(plan.get("antigen_evidence_tags"), list) else []
        rows = search_all_records(query, limit=500, antigen_class=antigen_class, antigen_evidence_tags=antigen_evidence_tags)
        if not rows:
            # The user can refine the target in the data search and review pages.
            trace.append({"stage": "search", "title": "查询本地数据", "detail": "没有匹配记录", "status": "needs_review"})
            run_id = create_run("find_tumor_antigens", mode, getattr(provider, "name", provider_name), model, query)
            result = {"status": "needs_review", "message": "暂时没有匹配记录。可以补充抗原名称、肽序列、PMID、来源类别或证据标签。", "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace}
            finish_run(run_id, "completed", result)
            return result
        trace.append({"stage": "search", "title": "查询本地数据", "detail": f"匹配 {len(rows)} 条记录，结果保留为待确认候选", "status": "completed"})
        run_id = create_run("find_tumor_antigens", mode, getattr(provider, "name", provider_name), model, query)
        result = {
            "status": "candidate",
            "records": rows,
            "antigen_class": antigen_class,
            "antigen_evidence_tags": antigen_evidence_tags,
            "needs_review": True,
            "message": "以下记录来自本地数据，分类和真实性仍需人工确认。",
            "run_id": run_id,
        }
        finish_run(run_id, "completed", result)
    elif task_type == "extract_candidate_fields":
        document_path = str(plan.get("document_path", "")).strip()
        if not document_path:
            trace.append({"stage": "evidence", "title": "读取论文证据", "detail": "缺少 PDF/TXT 路径或 PMID", "status": "needs_review"})
            run_id = create_run("extract_candidate_fields", mode, getattr(provider, "name", provider_name), model, instruction)
            result = {"status": "needs_review", "message": "请提供论文 PDF/TXT 路径或 PMID。", "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace}
            finish_run(run_id, "completed", result)
            return result
        trace.append({"stage": "evidence", "title": "读取论文证据", "detail": f"准备读取：{document_path}", "status": "running"})
        if plan.get("pmid"):
            study_id = f"PMID:{plan.get('pmid')}"
        elif re.match(r"^\s*doi\s*[:：]", document_path, re.IGNORECASE):
            study_id = "DOI:" + re.sub(r"^\s*doi\s*[:：]?\s*", "", document_path, flags=re.IGNORECASE)
        else:
            study_id = ""
        requested_profile = str(
            plan.get("data_profile")
            or (session_context or {}).get("data_profile")
            or "peptide_observation"
        ).strip()
        result = extract_candidate_fields_from_document(
            document_path, study_id, mode, provider_name, model, base_url,
            protocol=protocol, execution_plan=approved_plan_text,
            reasoning_effort=reasoning_effort,
            data_profile=requested_profile,
            conversation_id=conversation_id,
            progress_callback=progress_callback, pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
    else:
        query = str(plan.get("query") or instruction)
        rows = search_all_records(query, limit=100)
        if not rows:
            trace.append({"stage": "search", "title": "查询本地数据", "detail": "没有找到可评分的记录", "status": "needs_review"})
            run_id = create_run("propose_score_components", mode, getattr(provider, "name", provider_name), model, query)
            result = {"status": "needs_review", "message": "没有找到可评分的记录，请补充记录 ID、CDR3、肽或 MHC。", "needs_review": True, "route": plan, "run_id": run_id, "execution_trace": trace}
            finish_run(run_id, "completed", result)
            return result
        trace.append({"stage": "search", "title": "查询本地数据", "detail": f"匹配 {len(rows)} 条记录", "status": "completed"})
        score_context = {"scope": query, "records": rows}
        if approved_plan_text.strip():
            score_context["approved_plan"] = approved_plan_text.strip()
        result = run_agent(
            "propose_score_components", score_context, mode, provider_name, model,
            base_url=base_url, protocol=protocol, reasoning_effort=reasoning_effort,
            progress_callback=progress_callback, pause_callback=pause_callback,
            cancel_callback=cancel_callback,
        )
    agent_trace = result.get("execution_trace", []) if isinstance(result.get("execution_trace"), list) else []
    result["route"] = plan
    result["execution_trace"] = trace + agent_trace + [
        {"stage": "review", "title": "保存处理结果", "detail": "候选结果已生成；正式数据仍按审核模式处理", "status": "needs_review" if result.get("needs_review") else "completed"},
        {"stage": "write", "title": "数据库写入", "detail": "未直接修改正式记录" if mode != "direct_write" else "已按直接写入模式记录审计", "status": "completed"},
    ]
    _emit_agent_event(progress_callback, {"stage": "completed", "title": "任务完成", "detail": str(result.get("message") or "已生成候选结果")[:500], "status": "completed", "run_id": result.get("run_id", "")})
    return result

def run_queued_task(task_id: str, progress_callback=None,
                    pause_callback=None, cancel_callback=None) -> dict[str, Any]:
    conn = connect()
    task = conn.execute("SELECT * FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()
    if not task:
        conn.close()
        raise KeyError(f"Unknown task: {task_id}")
    if task["status"] not in {"queued", "failed"}:
        conn.close()
        raise ValueError(f"Task {task_id} is {task['status']}")
    # Claim the task atomically.  A double click or two workers must not both
    # observe the old queued state and execute the same Agent request.
    cursor = conn.execute(
        "UPDATE agent_tasks SET status=?, run_id=?, error=?, started_at=?, finished_at=NULL, attempt_count=COALESCE(attempt_count,0)+1, updated_at=? "
        "WHERE task_id=? AND status IN ('queued','failed')",
        ("running", "", "", utc_now(), utc_now(), task_id),
    )
    if cursor.rowcount != 1:
        current = conn.execute("SELECT status FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()
        conn.close()
        raise ValueError(f"Task {task_id} is already claimed ({current[0] if current else 'missing'})")
    conn.commit()
    conn.close()
    def task_progress(event: dict[str, Any] | None) -> None:
        payload = dict(event or {}) if isinstance(event, dict) else {}
        payload.setdefault("task_id", task_id)
        update_task_progress(task_id, payload)
        if callable(progress_callback):
            try:
                progress_callback(payload)
            except Exception:
                pass

    task_progress({
        "event": "started", "stage": "queue", "title": "任务开始",
        "detail": "已取得任务执行权，正在加载任务范围",
        "status": "running", "current": 0, "total": 0,
    })
    try:
        task_context = json.loads(task["input_json"])
        task_base_url = task_context.pop("base_url", None)
        task_protocol = task_context.pop("protocol", None)
        task_reasoning_effort = task_context.pop("reasoning_effort", None)
        execution_mode = str(task_context.pop("execution_mode", "execute") or "execute")
        if execution_mode == "plan":
            result = run_natural_language_plan(
                str(task_context.get("instruction", task_context.get("scope", ""))),
                task["provider"], task["model"], task_base_url, task_protocol,
                task_reasoning_effort,
                task_context.get("session_context") if isinstance(task_context.get("session_context"), dict) else None,
                task_context.get("conversation") if isinstance(task_context.get("conversation"), list) else None,
                progress_callback=task_progress,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        elif task["task_type"] in {"natural_language", "自然语言任务"}:
            result = run_natural_language_task(
                str(task_context.get("instruction", task_context.get("scope", ""))),
                task["mode"], task["provider"], task["model"], task_base_url, task_protocol,
                task_reasoning_effort,
                session_context=task_context.get("session_context") if isinstance(task_context.get("session_context"), dict) else None,
                conversation=task_context.get("conversation") if isinstance(task_context.get("conversation"), list) else None,
                progress_callback=task_progress,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        elif task["task_type"] == "extract_literature":
            task_context["search_id"] = str(task_context.get("search_id") or "")
            # Older pipeline runs stored all search hits in the task payload.
            # Revalidate the source cache before handing the task to the
            # natural-language runner, so blocked/paywalled records are not
            # retried as if they were ready for extraction.
            raw_candidate_ids = task_context.get("candidate_ids")
            if isinstance(raw_candidate_ids, list):
                allow_abstract = bool(task_context.get("include_abstract"))
                eligible_ids, removed_count = _filter_extractable_candidate_ids(
                    raw_candidate_ids, allow_abstract=allow_abstract,
                )
                task_context["candidate_ids"] = eligible_ids
                task_context["source_filter_summary"] = {
                    "requested_count": len(raw_candidate_ids),
                    "eligible_count": len(eligible_ids),
                    "excluded_count": removed_count,
                    "reason": "仅保留已缓存且可供抽取的全文",
                }
            result = run_natural_language_task(
                str(task_context.get("instruction", "抽取这些论文")),
                task["mode"], task["provider"], task["model"], task_base_url, task_protocol,
                task_reasoning_effort,
                session_context={
                    "search_id": task_context.get("search_id", ""),
                    "candidate_ids": task_context.get("candidate_ids", []),
                    "data_profile": task_context.get("data_profile", "peptide_observation"),
                    "processing_mode": task_context.get("processing_mode", "unprocessed"),
                    "last_task_type": "extract_literature",
                    "last_query": task_context.get("scope", ""),
                },
                conversation_id=str(task_context.get("conversation_id") or task.get("conversation_id") or ""),
                progress_callback=task_progress,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        elif task["task_type"] == "extract_candidate_fields":
            source = str(task_context.get("source") or "").strip()
            if not source:
                raise ValueError("单篇论文任务缺少来源文件，无法恢复")
            result = extract_candidate_fields_from_document(
                source,
                str(task_context.get("study_id") or ""),
                task["mode"], task["provider"], task["model"],
                task_base_url, task_protocol,
                evidence_tags=task_context.get("evidence_tags") if isinstance(task_context.get("evidence_tags"), list) else None,
                reasoning_effort=task_reasoning_effort,
                data_profile=str(task_context.get("data_profile") or "peptide_observation"),
                conversation_id=str(task_context.get("conversation_id") or task.get("conversation_id") or ""),
                progress_callback=task_progress,
                resume_run_id=str(task_context.get("direct_run_id") or task.get("run_id") or "") or None,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        else:
            result = run_agent(
                task["task_type"], task_context, task["mode"], task["provider"], task["model"],
                base_url=task_base_url, protocol=task_protocol,
                reasoning_effort=task_reasoning_effort,
                progress_callback=task_progress,
                pause_callback=pause_callback,
                cancel_callback=cancel_callback,
            )
        source_filter_summary = task_context.get("source_filter_summary")
        if isinstance(source_filter_summary, dict):
            # Keep the filtering decision visible to the queue result and the
            # Agent transcript without storing the full task payload again.
            result = dict(result) if isinstance(result, dict) else {"result": result}
            result["source_filter_summary"] = source_filter_summary
            excluded = int(source_filter_summary.get("excluded_count") or 0)
            if excluded:
                result["message"] = (
                    f"已按本地缓存重新筛选：排除 {excluded} 篇没有可处理全文的论文；"
                    f"实际进入抽取范围 {int(source_filter_summary.get('eligible_count') or 0)} 篇。"
                    + (f" {result.get('message', '')}" if result.get("message") else "")
                )
        result = result if isinstance(result, dict) else {"result": result}
        finished_at = utc_now()
        final_status = (
            "cancelled" if isinstance(result, dict) and result.get("status") == "cancelled"
            else "paused" if isinstance(result, dict) and (result.get("status") == "paused" or result.get("auto_paused"))
            else "completed"
        )
        final_event = {
            "event": "completed", "stage": "queue", "title": "任务完成",
            "detail": str(result.get("message") or "任务已完成，结果已保存"),
            "status": final_status, "run_id": str(result.get("run_id") or ""),
            "current": int(result.get("processed_count") or result.get("selected_count") or 0),
            "total": int(result.get("selected_count") or 0),
        }
        update_task_progress(task_id, final_event, status=final_status)
        conn = connect()
        conn.execute("UPDATE agent_tasks SET status=?, run_id=?, finished_at=?, updated_at=? WHERE task_id=?", (final_status, result.get("run_id", ""), finished_at if final_status == "completed" else None, finished_at, task_id))
        conn.commit()
        conn.close()
        return result
    except Exception as exc:
        failure_event = {
            "event": "error", "stage": "queue", "title": "任务失败",
            "detail": str(exc), "status": "failed", "task_id": task_id,
        }
        update_task_progress(task_id, failure_event, status="failed")
        conn = connect()
        failed_at = utc_now()
        conn.execute("UPDATE agent_tasks SET status=?, error=?, finished_at=?, updated_at=? WHERE task_id=?", ("failed", str(exc), failed_at, failed_at, task_id))
        conn.commit()
        conn.close()
        raise
