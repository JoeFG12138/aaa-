"""Sub-agent delegation for the general Agent.

The parent Agent decides which independent sub-tasks can run in parallel.  Each
sub-task is executed through the same audited ``run_agent`` entry point with a
smaller tool budget, and every delegation is written to the audit log.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

MAX_SUBTASKS = 6
MAX_INSTRUCTION_CHARS = 4000


def _normalize_tasks(tasks: Any) -> list[dict[str, str]]:
    if isinstance(tasks, str):
        try:
            tasks = json.loads(tasks)
        except ValueError as exc:
            raise ValueError("子任务必须是 JSON 数组或对象列表") from exc
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("delegate_to_agents 需要提供至少一个子任务")
    if len(tasks) > MAX_SUBTASKS:
        raise ValueError(f"一次最多委派 {MAX_SUBTASKS} 个子任务")
    cleaned: list[dict[str, str]] = []
    for index, item in enumerate(tasks):
        if isinstance(item, str):
            item = {"instruction": item}
        if not isinstance(item, dict):
            continue
        instruction = str(item.get("instruction") or item.get("task") or "").strip()
        if not instruction:
            continue
        if len(instruction) > MAX_INSTRUCTION_CHARS:
            instruction = instruction[:MAX_INSTRUCTION_CHARS]
        cleaned.append({
            "label": str(item.get("label") or f"子任务 {index + 1}"),
            "instruction": instruction,
            "skill_id": str(item.get("skill_id") or "").strip(),
        })
    if not cleaned:
        raise ValueError("没有有效的子任务指令")
    return cleaned


def _summarize(result: Any) -> str:
    if isinstance(result, dict):
        for key in ("answer", "message", "summary"):
            value = str(result.get(key) or "").strip()
            if value:
                return value[:4000]
        try:
            return json.dumps(result, ensure_ascii=False, default=str)[:4000]
        except Exception:
            return str(result)[:4000]
    return str(result or "")[:4000]


def _run_one(task: dict[str, str], parent_context: dict[str, Any],
             provider_config: dict[str, Any]) -> dict[str, Any]:
    from agent_backend import run_agent

    context = {
        key: value for key, value in (parent_context or {}).items()
        if key not in {"delegated_tasks", "pending_plan", "routing"}
    }
    context.update({
        "instruction": task["instruction"],
        "scope": task["instruction"],
        "delegated": True,
        "delegate_label": task["label"],
    })
    if task.get("skill_id"):
        context["skill_id"] = task["skill_id"]
    config = dict(provider_config or {})
    kwargs = {
        "mode": str(config.get("mode") or "candidate"),
        "provider_name": str(config.get("provider_name") or "openai"),
        "model": str(config.get("model") or ""),
        "base_url": config.get("base_url"),
        "protocol": config.get("protocol") or "auto",
        "reasoning_effort": config.get("reasoning_effort") or "auto",
        "max_tool_rounds": max(1, min(int(config.get("max_tool_rounds") or 4), 6)),
        "progress_callback": None,
    }
    result = run_agent("general_agent", context, **kwargs)
    return {
        "label": task["label"],
        "instruction": task["instruction"],
        "skill_id": task.get("skill_id", ""),
        "run_id": str(result.get("run_id") or "") if isinstance(result, dict) else "",
        "status": str(result.get("status") or "completed") if isinstance(result, dict) else "completed",
        "summary": _summarize(result),
    }


def _write_audit(parent_run_id: str, actor: str, payload: dict[str, Any]) -> None:
    from agent_backend import connect, stable_id, utc_now

    conn = connect()
    conn.execute(
        "INSERT INTO audit_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            stable_id("audit", f"delegation|{parent_run_id or time.time_ns()}"),
            "agent_delegation", str(parent_run_id or "parent"),
            "subtasks", "", json.dumps(payload, ensure_ascii=False, default=str)[:4000],
            "多智能体任务委派", "[]", str(parent_run_id or ""), actor or "gui_user", utc_now(),
        ),
    )
    conn.commit()


def run_delegation(tasks: Any, context: dict[str, Any] | None = None,
                   *, mode: str = "parallel", provider_config: dict[str, Any] | None = None,
                   actor: str = "gui_user") -> dict[str, Any]:
    """Execute sub-tasks and return an aggregated, auditable result."""
    cleaned = _normalize_tasks(tasks)
    ctx = dict(context or {})
    config = dict(provider_config or {})
    parent_run_id = str(
        ctx.get("parent_run_id") or ctx.get("run_id") or ctx.get("agent_run_id") or ""
    )
    mode = "sequential" if str(mode or "").strip().lower() == "sequential" else "parallel"
    results: list[dict[str, Any]] = []
    if mode == "sequential":
        for task in cleaned:
            try:
                results.append(_run_one(task, ctx, config))
            except Exception as exc:
                results.append({
                    "label": task["label"], "instruction": task["instruction"],
                    "status": "failed", "summary": str(exc)[:2000],
                })
    else:
        workers = max(1, min(3, len(cleaned)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_run_one, task, ctx, config): task for task in cleaned}
            for future in as_completed(futures):
                task = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append({
                        "label": task["label"], "instruction": task["instruction"],
                        "status": "failed", "summary": str(exc)[:2000],
                    })
    order = {task["label"]: index for index, task in enumerate(cleaned)}
    results.sort(key=lambda item: order.get(str(item.get("label") or ""), 999))
    payload = {
        "mode": mode,
        "count": len(results),
        "results": results,
        "aggregated": "\n\n".join(
            f"[{item.get('label')}] {item.get('summary') or item.get('status')}" for item in results
        )[:12000],
    }
    try:
        _write_audit(parent_run_id, actor, payload)
    except Exception:
        pass
    return payload


def list_delegations(limit: int = 50) -> list[dict[str, Any]]:
    from agent_backend import connect

    conn = connect()
    rows = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='agent_delegation' ORDER BY created_at DESC LIMIT ?",
        (max(1, min(int(limit or 50), 500)),),
    ).fetchall()
    return [dict(row) for row in rows]
