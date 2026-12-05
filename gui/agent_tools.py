"""Explicit tool registry and JSON contracts for the curation Agent.

The model is allowed to propose work, but all data access and mutations go
through this registry.  The registry is intentionally small and serializable
so the same contracts can be used by the desktop UI, batch workers, and an
eventual API service.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

_APP_ROOT = Path(__file__).resolve().parents[1]
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

RATE_LIMIT_PATH = _APP_ROOT / "data" / "tool_limits.json"
DEFAULT_RATE_LIMITS: dict[str, dict[str, int]] = {
    "*": {"calls": 120, "window": 60, "concurrency": 8},
    "web_search": {"calls": 30, "window": 60, "concurrency": 3},
    "web_fetch": {"calls": 30, "window": 60, "concurrency": 3},
    "execute_command": {"calls": 10, "window": 60, "concurrency": 2},
    "run_python_script": {"calls": 10, "window": 60, "concurrency": 2},
    "run_tests": {"calls": 6, "window": 60, "concurrency": 2},
    "peptide_literature_pipeline": {"calls": 3, "window": 60, "concurrency": 1},
    "delegate_to_agents": {"calls": 3, "window": 60, "concurrency": 2},
}
_RATE_LOCK = threading.RLock()
_RATE_BUCKETS: dict[str, deque[float]] = {}
_RATE_SEMAPHORES: dict[tuple[str, int], threading.BoundedSemaphore] = {}


class ToolRateLimitError(RuntimeError):
    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after or 0))


def load_rate_limits() -> dict[str, dict[str, int]]:
    limits = {key: dict(value) for key, value in DEFAULT_RATE_LIMITS.items()}
    if RATE_LIMIT_PATH.exists():
        try:
            value = json.loads(RATE_LIMIT_PATH.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(item, dict):
                        limits[str(key)] = {
                            "calls": max(1, int(item.get("calls", 120))),
                            "window": max(1, int(item.get("window", 60))),
                            "concurrency": max(1, int(item.get("concurrency", 8))),
                        }
        except (OSError, ValueError, TypeError):
            pass
    return limits


def save_rate_limits(value: dict[str, Any]) -> dict[str, dict[str, int]]:
    cleaned: dict[str, dict[str, int]] = {}
    for key, item in (value or {}).items():
        if not isinstance(item, dict):
            continue
        try:
            cleaned[str(key)] = {
                "calls": max(1, int(item.get("calls", 120))),
                "window": max(1, int(item.get("window", 60))),
                "concurrency": max(1, int(item.get("concurrency", 8))),
            }
        except (TypeError, ValueError):
            continue
    RATE_LIMIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RATE_LIMIT_PATH.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    with _RATE_LOCK:
        for key in list(_RATE_SEMAPHORES):
            if key[0] not in cleaned and key[0] != "*":
                _RATE_SEMAPHORES.pop(key, None)
    return cleaned


def _tool_rate_limit(name: str) -> dict[str, int]:
    limits = load_rate_limits()
    return dict(limits.get(name) or limits.get("*") or DEFAULT_RATE_LIMITS["*"])


def _acquire_rate_limit(name: str):
    limit = _tool_rate_limit(name)
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = _RATE_BUCKETS.setdefault(name, deque())
        window = float(limit["window"])
        while bucket and now - bucket[0] >= window:
            bucket.popleft()
        if len(bucket) >= int(limit["calls"]):
            retry_after = max(0.1, window - (now - bucket[0]))
            raise ToolRateLimitError(
                f"工具 {name} 调用过于频繁：{limit['calls']} 次 / {limit['window']} 秒，"
                f"请在 {retry_after:.1f} 秒后重试。",
                retry_after=retry_after,
            )
        bucket.append(now)
        key = (name, int(limit["concurrency"]))
        semaphore = _RATE_SEMAPHORES.setdefault(key, threading.BoundedSemaphore(key[1]))
    acquired = semaphore.acquire(timeout=float(limit["window"]))
    if not acquired:
        raise ToolRateLimitError(f"工具 {name} 并发调用已满，请稍后重试。", retry_after=1.0)

    def release() -> None:
        semaphore.release()

    return release


def rate_limit_status() -> list[dict[str, Any]]:
    limits = load_rate_limits()
    now = time.monotonic()
    rows: list[dict[str, Any]] = []
    with _RATE_LOCK:
        for name, limit in sorted(limits.items()):
            bucket = _RATE_BUCKETS.get(name, deque())
            rows.append({
                "tool": name,
                "calls": int(limit.get("calls", 0)),
                "window": int(limit.get("window", 0)),
                "concurrency": int(limit.get("concurrency", 0)),
                "recent": sum(1 for stamp in bucket if now - stamp < float(limit.get("window", 60))),
            })
    return rows


class ToolValidationError(ValueError):
    pass


def validate_json(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """Validate the subset of JSON Schema used by the workbench contracts."""
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            raise ToolValidationError(f"{path} must be an object")
        for key in schema.get("required", []):
            if key not in value:
                raise ToolValidationError(f"{path}.{key} is required")
        properties = schema.get("properties", {})
        for key, item in value.items():
            if key in properties:
                validate_json(item, properties[key], f"{path}.{key}")
    elif expected == "array":
        if not isinstance(value, list):
            raise ToolValidationError(f"{path} must be an array")
        item_schema = schema.get("items")
        if item_schema:
            for index, item in enumerate(value):
                validate_json(item, item_schema, f"{path}[{index}]")
    elif expected == "string" and not isinstance(value, str):
        raise ToolValidationError(f"{path} must be a string")
    elif expected == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
        raise ToolValidationError(f"{path} must be an integer")
    elif expected == "boolean" and not isinstance(value, bool):
        raise ToolValidationError(f"{path} must be a boolean")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolValidationError(f"{path} has an invalid value")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any] | None
    requires_review: bool = False

    def model_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise KeyError(f"Tool already registered: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolValidationError(f"Unknown tool: {name}") from exc

    def schemas(self) -> list[dict[str, Any]]:
        return [self._tools[name].model_schema() for name in sorted(self._tools)]

    def execute(self, name: str, arguments: dict[str, Any], agent_run_id: str = "") -> dict[str, Any]:
        spec = self.get(name)
        release = _acquire_rate_limit(name)
        try:
            validate_json(arguments, spec.parameters, f"{name}.arguments")
            if spec.handler is None:
                raise ToolValidationError(f"Tool requires an Agent implementation: {name}")
            result = spec.handler(arguments)
            envelope = {
                "tool": name,
                "input": arguments,
                "data": result,
                "agent_run_id": agent_run_id,
                "requires_review": spec.requires_review,
            }
            validate_json(envelope, TOOL_RESULT_SCHEMA, f"{name}.result")
            return envelope
        finally:
            release()


TOOL_RESULT_SCHEMA = {
    "type": "object",
    "required": ["tool", "data", "agent_run_id", "requires_review"],
    "properties": {
        "tool": {"type": "string"},
        "input": {"type": "object"},
        "agent_run_id": {"type": "string"},
        "requires_review": {"type": "boolean"},
    },
}


AGENT_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["status", "proposals", "label_suggestions", "conflicts", "score_suggestions", "needs_review"],
    "properties": {
        "status": {"type": "string", "enum": ["candidate", "needs_review", "no_change"]},
        "proposals": {"type": "array", "items": {
            "type": "object",
            # Entity metadata is completed deterministically by the backend
            # when a model omits it. This keeps one malformed item from
            # discarding an otherwise evidence-backed peptide observation.
            "required": ["field_name", "proposed_value", "evidence_ids", "locator", "rationale"],
            "properties": {
                "entity_type": {"type": "string"},
                "entity_id": {"type": "string"},
                "field_name": {"type": "string"},
                "evidence_ids": {"type": "array"},
                "locator": {"type": "string"},
                "rationale": {"type": "string"},
                "uncertainty": {"type": "string"},
            },
        }},
        "label_suggestions": {"type": "array", "items": {
            "type": "object",
            "required": ["label_key", "subject_type", "subject_id", "ai_confidence", "evidence_strength", "locator_status", "evidence_ids", "locator", "quote", "rationale", "uncertainty"],
            "properties": {
                "label_key": {"type": "string"},
                "subject_type": {"type": "string"},
                "subject_id": {"type": "string"},
                "ai_confidence": {"type": "string", "enum": ["weak", "medium", "strong"]},
                "evidence_strength": {"type": "string", "enum": ["weak", "medium", "strong", "unknown"]},
                "locator_status": {"type": "string", "enum": ["fulltext", "supplement", "abstract", "metadata", "missing"]},
                "evidence_ids": {"type": "array"},
                "locator": {"type": "string"},
                "quote": {"type": "string"},
                "rationale": {"type": "string"},
                "uncertainty": {"type": "string"},
            },
        }},
        "new_label_proposals": {"type": "array", "items": {
            "type": "object",
            "required": ["label_name", "description", "evidence_ids", "locator"],
            "properties": {
                "label_key": {"type": "string"},
                "label_name": {"type": "string"},
                "description": {"type": "string"},
                "group_key": {"type": "string"},
                "scope": {"type": "string"},
                "evidence_ids": {"type": "array"},
                "locator_status": {"type": "string"},
                "locator": {"type": "string"},
                "quote": {"type": "string"},
                "rationale": {"type": "string"},
                "uncertainty": {"type": "string"},
                "ai_confidence": {"type": "string"},
                "evidence_strength": {"type": "string"},
                "relation_hint": {"type": "string"},
            },
        }},
        "conflicts": {"type": "array"},
        "score_suggestions": {"type": "array"},
        "peptide_records": {"type": "array", "items": {"type": "object"}},
        "experimental_observations": {"type": "array", "items": {"type": "object"}},
        "classification_suggestions": {"type": "array", "items": {"type": "object"}},
        "field_uncertainty": {"type": "array", "items": {"type": "object"}},
        "run_id": {"type": "string"},
        "needs_review": {"type": "boolean"},
        "tool_calls": {"type": "array", "items": {
            "type": "object",
            "required": ["name", "arguments"],
            "properties": {
                "name": {"type": "string"},
                "arguments": {"type": "object"},
            },
        }},
    },
}


def register_general_agent_tools(registry: "ToolRegistry") -> None:
    """Register general workspace, research, execution and domain tools."""
    from general_agent import domain_tools, general_tools, workspace
    from general_agent import memory as memory_store
    from general_agent import multi_agent
    from general_agent import skills as skill_store

    registry.register(ToolSpec(
        "load_skill",
        "Load the full instructions of one bundled skill. Call this before starting a skill workflow.",
        {"type": "object", "properties": {"skill_id": {"type": "string"}}, "required": ["skill_id"]},
        lambda a: skill_store.get_skill(a["skill_id"]),
    ))
    registry.register(ToolSpec(
        "recall_memory",
        "Search session, project or user-preference memory for background context.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "scope": {"type": "string", "enum": ["session", "project", "user"]},
            "limit": {"type": "integer"},
        }, "required": ["query"]},
        lambda a: {
            "scope": str(a.get("scope") or "project"),
            "items": memory_store.search_memory(
                a["query"], scope=str(a.get("scope") or "project"), limit=int(a.get("limit", 20)),
            ),
        },
    ))
    registry.register(ToolSpec(
        "list_memories", "List stored memories ordered by pin state and recency.",
        {"type": "object", "properties": {
            "scope": {"type": "string", "enum": ["session", "project", "user"]},
            "limit": {"type": "integer"},
        }},
        lambda a: {
            "scope": str(a.get("scope") or "project"),
            "items": memory_store.list_memory(str(a.get("scope") or "project"), limit=int(a.get("limit", 50))),
        },
    ))
    registry.register(ToolSpec(
        "remember",
        "Store a durable note, project fact or user preference for later turns.",
        {"type": "object", "properties": {
            "text": {"type": "string"},
            "scope": {"type": "string", "enum": ["session", "project", "user"]},
            "kind": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}},
            "pinned": {"type": "boolean"},
        }, "required": ["text"]},
        lambda a: memory_store.append_memory(
            a["text"], scope=str(a.get("scope") or "project"), kind=str(a.get("kind") or "note"),
            tags=a.get("tags") or [], pinned=bool(a.get("pinned", False)),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "forget_memory", "Remove one stored memory entry by ID.",
        {"type": "object", "properties": {
            "entry_id": {"type": "string"},
            "scope": {"type": "string", "enum": ["session", "project", "user"]},
        }, "required": ["entry_id"]},
        lambda a: memory_store.forget_memory(a["entry_id"], scope=str(a.get("scope") or "project")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "list_skill_versions", "List published versions and release history of one skill.",
        {"type": "object", "properties": {"skill_id": {"type": "string"}}, "required": ["skill_id"]},
        lambda a: {"skill_id": a["skill_id"], "versions": skill_store.list_skill_versions(a["skill_id"])},
    ))
    registry.register(ToolSpec(
        "publish_skill", "Publish the current skill instructions as a versioned snapshot.",
        {"type": "object", "properties": {
            "skill_id": {"type": "string"}, "version": {"type": "string"}, "note": {"type": "string"},
        }, "required": ["skill_id", "version"]},
        lambda a: skill_store.publish_skill(
            a["skill_id"], a["version"], note=str(a.get("note") or ""),
            actor=str(a.get("actor") or "agent"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "activate_skill_version", "Activate a previously published skill version as the working instructions.",
        {"type": "object", "properties": {
            "skill_id": {"type": "string"}, "version": {"type": "string"},
        }, "required": ["skill_id", "version"]},
        lambda a: skill_store.activate_skill_version(a["skill_id"], a["version"]),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "delegate_to_agents",
        "Run independent sub-tasks with sub-agents and aggregate their audited results.",
        {"type": "object", "properties": {
            "tasks": {"type": "array", "items": {"type": "object", "properties": {
                "label": {"type": "string"}, "instruction": {"type": "string"},
                "skill_id": {"type": "string"},
            }, "required": ["instruction"]}},
            "mode": {"type": "string", "enum": ["parallel", "sequential"]},
            "_runtime_context": {"type": "object"},
        }, "required": ["tasks"]},
        lambda a: multi_agent.run_delegation(
            a["tasks"], a.get("_runtime_context") or {},
            mode=str(a.get("mode") or "parallel"),
            provider_config=(a.get("_runtime_context") or {}).get("provider_config") or {},
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "list_delegations", "List recent audited multi-agent delegations.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        lambda a: {"items": multi_agent.list_delegations(int(a.get("limit", 50)))},
    ))
    registry.register(ToolSpec(
        "list_directory", "List files and directories inside the safe workspace.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "recursive": {"type": "boolean"}, "limit": {"type": "integer"},
        }},
        lambda a: workspace.list_directory(a.get("path", ""), bool(a.get("recursive", False)), int(a.get("limit", 300))),
    ))
    registry.register(ToolSpec(
        "read_file", "Read a UTF-8 text file from the safe workspace.",
        {"type": "object", "properties": {"path": {"type": "string"}, "max_bytes": {"type": "integer"}}, "required": ["path"]},
        lambda a: workspace.read_file(a["path"], int(a.get("max_bytes", 2097152))),
    ))
    registry.register(ToolSpec(
        "write_file", "Create or overwrite a text file inside the safe workspace.",
        {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]},
        lambda a: workspace.write_file(a["path"], a["content"]),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "apply_patch", "Replace one exact text occurrence in a workspace file.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "search": {"type": "string"},
            "replace": {"type": "string"}, "occurrence": {"type": "integer"},
        }, "required": ["path", "search", "replace"]},
        lambda a: workspace.apply_patch(a["path"], a["search"], a["replace"], int(a.get("occurrence", 0))),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "search_files", "Search file names and text content inside the safe workspace.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "path": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": ["query"]},
        lambda a: workspace.search_files(a["query"], a.get("path", ""), int(a.get("limit", 100))),
    ))
    registry.register(ToolSpec(
        "move_file", "Move or rename a file inside the safe workspace.",
        {"type": "object", "properties": {
            "source": {"type": "string"}, "destination": {"type": "string"},
        }, "required": ["source", "destination"]},
        lambda a: workspace.move_file(a["source"], a["destination"]),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "delete_file", "Move a workspace file into the workspace trash.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda a: workspace.delete_file(a["path"]),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "list_snapshots", "List recent pre-change file snapshots and whether they were undone.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        lambda a: workspace.list_snapshots(int(a.get("limit", 50))),
    ))
    registry.register(ToolSpec(
        "undo_last_change", "Restore the newest workspace snapshot for one file or for the last change.",
        {"type": "object", "properties": {"path": {"type": "string"}}},
        lambda a: workspace.undo_last_change(a.get("path", "")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "web_search", "Search the public web and return compact source candidates.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": ["query"]},
        lambda a: general_tools.web_search(a["query"], int(a.get("limit", 5))),
    ))
    registry.register(ToolSpec(
        "web_fetch", "Fetch a public web page and extract readable text.",
        {"type": "object", "properties": {
            "url": {"type": "string"}, "max_chars": {"type": "integer"},
        }, "required": ["url"]},
        lambda a: general_tools.web_fetch(a["url"], int(a.get("max_chars", 20000))),
    ))
    registry.register(ToolSpec(
        "read_spreadsheet", "Read rows from an XLSX workbook in the workspace.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "sheet": {"type": "string"},
            "max_rows": {"type": "integer"}, "max_cols": {"type": "integer"},
        }, "required": ["path"]},
        lambda a: general_tools.read_spreadsheet(
            a["path"], a.get("sheet", ""), int(a.get("max_rows", 200)), int(a.get("max_cols", 40))
        ),
    ))
    registry.register(ToolSpec(
        "read_docx", "Read paragraphs and tables from a Word document in the workspace.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "max_chars": {"type": "integer"},
        }, "required": ["path"]},
        lambda a: general_tools.read_docx(a["path"], int(a.get("max_chars", 20000))),
    ))
    registry.register(ToolSpec(
        "generate_report", "Generate a Markdown or Word report in the workspace.",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "sections": {"type": "array", "items": {"type": "object"}},
            "path": {"type": "string"}, "format": {"type": "string", "enum": ["md", "docx"]},
        }, "required": ["title", "sections"]},
        lambda a: general_tools.generate_report(a["title"], a["sections"], a.get("path", ""), a.get("format", "md")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "export_xlsx", "Write tabular results to an xlsx workbook in the workspace. Each sheet has name and rows.",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "path": {"type": "string"},
            "sheets": {"type": "array", "items": {"type": "object"}},
        }, "required": ["sheets"]},
        lambda a: general_tools.export_xlsx(a.get("path", ""), a["sheets"], a.get("title", "数据导出")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "render_chart", "Render a bar, barh, line, area, scatter or pie chart to png/svg/pdf in the workspace.",
        {"type": "object", "properties": {
            "chart_type": {"type": "string", "enum": ["bar", "barh", "line", "area", "scatter", "pie"]},
            "title": {"type": "string"}, "path": {"type": "string"},
            "labels": {"type": "array", "items": {"type": "string"}},
            "series": {"type": "array", "items": {"type": "object"}},
            "x_label": {"type": "string"}, "y_label": {"type": "string"},
            "format": {"type": "string", "enum": ["png", "svg", "pdf"]},
            "width": {"type": "integer"}, "height": {"type": "integer"},
        }, "required": ["labels", "series"]},
        lambda a: general_tools.render_chart(
            a.get("path", ""), a.get("chart_type", "bar"), a.get("title", ""),
            a["labels"], a["series"], a.get("x_label", ""), a.get("y_label", ""),
            a.get("format", "png"), int(a.get("width", 10)), int(a.get("height", 6)),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "export_pdf", "Render a text report with headings and body lines to PDF in the workspace.",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "subtitle": {"type": "string"}, "path": {"type": "string"},
            "sections": {"type": "array", "items": {"type": "object"}},
        }, "required": ["sections"]},
        lambda a: general_tools.export_pdf(
            a.get("path", ""), a.get("title", "分析报告"), a["sections"], a.get("subtitle", ""),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "run_python_script", "Run a Python script from the workspace with a timeout.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "integer"},
        }, "required": ["path"]},
        lambda a: general_tools.run_python_script(a["path"], a.get("args", []), int(a.get("timeout", 120))),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "run_tests", "Run pytest against workspace tests with a timeout.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "timeout": {"type": "integer"},
        }},
        lambda a: general_tools.run_tests(a.get("path", ""), int(a.get("timeout", 180))),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "execute_command", "Run a shell-free allow-listed command inside the workspace.",
        {"type": "object", "properties": {
            "argv": {"type": "array", "items": {"type": "string"}}, "timeout": {"type": "integer"},
        }, "required": ["argv"]},
        lambda a: general_tools.execute_command(a["argv"], int(a.get("timeout", 120))),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "peptide_quick_search", "Search tumor-antigen peptide records across CSV and SQLite layers.",
        {"type": "object", "properties": {
            "query": {"type": "string", "description": "Peptide sequence, CDR3, HLA allele or free-text term; substring match."},
            "limit": {"type": "integer", "description": "Maximum records to return (1-500)."},
            "antigen_class": {"type": "string", "description": "Optional antigen class; leave empty for all classes."},
            "source": {"type": "string", "description": "Optional exact source database such as VDJdb or IEDB; leave empty for all sources."},
        }, "required": ["query"]},
        lambda a: domain_tools.peptide_quick_search(
            a["query"], int(a.get("limit", 50)), a.get("antigen_class", ""), a.get("source", "")
        ),
    ))
    registry.register(ToolSpec(
        "search_peptides_fulltext", "Full-text search across all observation fields, study metadata and peptide sequences (FTS5).",
        {"type": "object", "properties": {
            "query": {"type": "string", "description": "Free text, peptide sequence, HLA, gene or phrase."},
            "limit": {"type": "integer"},
            "mode": {"type": "string", "enum": ["phrase", "any", "all", "prefix"]},
            "antigen_class": {"type": "string"},
            "source": {"type": "string"},
        }, "required": ["query"]},
        lambda a: domain_tools.search_peptides_fulltext(
            a["query"], int(a.get("limit", 50)), a.get("mode", "phrase"),
            a.get("antigen_class", ""), a.get("source", ""),
        ),
    ))
    registry.register(ToolSpec(
        "verify_peptide_evidence", "Check whether evidence quotes anchor a peptide or only weakly relate to it.",
        {"type": "object", "properties": {
            "peptide": {"type": "string"}, "evidence_ids": {"type": "array", "items": {"type": "string"}},
            "study_id": {"type": "string"}, "limit": {"type": "integer"},
        }},
        lambda a: domain_tools.verify_peptide_evidence(
            a.get("peptide", ""), a.get("evidence_ids", []), a.get("study_id", ""), int(a.get("limit", 1000))
        ),
    ))
    registry.register(ToolSpec(
        "classifier_status_tool", "Inspect the peptide origin classifier artifact status.",
        {"type": "object", "properties": {}},
        lambda a: domain_tools.classifier_status_tool(),
    ))
    registry.register(ToolSpec(
        "peptide_literature_pipeline", "Discover and prepare tumor-antigen peptide literature for extraction.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}},
            "max_records": {"type": "integer"}, "provider": {"type": "string"},
            "model": {"type": "string"}, "base_url": {"type": "string"},
            "protocol": {"type": "string"}, "create_extraction_task": {"type": "boolean"},
        }, "required": ["query"]},
        lambda a: domain_tools.peptide_literature_pipeline(
            a["query"], a.get("sources"), int(a.get("max_records", 1000)),
            a.get("provider", "openai"), a.get("model", ""), a.get("base_url", ""),
            a.get("protocol", "auto"), bool(a.get("create_extraction_task", True)),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "evaluate_domain_agent", "Evaluate retrieval, evidence and extraction metrics from a local case file.",
        {"type": "object", "properties": {
            "cases_path": {"type": "string"}, "k": {"type": "integer"},
        }, "required": ["cases_path"]},
        lambda a: domain_tools.evaluate_domain_agent(a["cases_path"], int(a.get("k", 5))),
    ))
    registry.register(ToolSpec(
        "list_entity_observations",
        "List every observation attached to one peptide entity across papers: study, journal, review status, class, MHC, assay and evidence IDs.",
        {"type": "object", "properties": {
            "peptide": {"type": "string", "description": "Peptide sequence; exact match first, then a sequence fragment."},
            "entity_id": {"type": "string", "description": "Stable entity id such as peptide_d464aa4ee7f62813; takes precedence over peptide."},
            "limit": {"type": "integer", "description": "Maximum observations to return (1-200, default 50)."},
        }},
        lambda a: domain_tools.list_entity_observations(
            a.get("peptide", ""), a.get("entity_id", ""), int(a.get("limit", 50))
        ),
    ))
    registry.register(ToolSpec(
        "diff_entity_across_studies",
        "Compare one peptide entity's fields across all papers and separate consistent values from conflicting ones.",
        {"type": "object", "properties": {
            "peptide": {"type": "string"},
            "entity_id": {"type": "string"},
            "fields": {"type": "array", "items": {"type": "string"},
                       "description": "Optional subset such as [\"mhc_allele\",\"assay\",\"provisional_class\"]; default compares all tracked fields."},
        }},
        lambda a: domain_tools.diff_entity_across_studies(
            a.get("peptide", ""), a.get("entity_id", ""), a.get("fields")
        ),
    ))


def register_mcp_tools(registry: "ToolRegistry") -> None:
    """Expose tools discovered from configured MCP servers."""
    from general_agent import mcp
    from general_agent import permissions

    descriptors = mcp.tool_descriptors()
    for item in descriptors:
        name = str(item["name"])
        server_id = str(item["server_id"])
        remote_name = str(item["remote_name"])
        requires_review = bool(item.get("requires_review", True))
        registry.register(ToolSpec(
            name,
            str(item["description"]),
            dict(item["parameters"]),
            lambda a, _s=server_id, _t=remote_name: mcp.call_tool(_s, _t, a),
            requires_review=requires_review,
        ))
        permissions.register_runtime_tools(
            [name], auto_approve=not requires_review, level="L0" if not requires_review else "L2",
        )


def build_default_registry() -> ToolRegistry:
    """Build handlers lazily to avoid a module import cycle with agent_backend."""
    from agent_backend import (
        approve_candidate,
        review_candidate_classification,
        extract_candidate_fields_from_document,
        export_audit_report,
        export_database_release,
        fetch_article_fulltext,
        open_document_for_agent,
        read_document_for_agent,
        search_document_for_agent,
        fetch_article_metadata,
        get_pair_group,
        get_literature_field_status,
        merge_pair_evidence,
        get_source_file,
        get_source_locator,
        import_source_file,
        get_import_review_stats,
        list_studies,
        list_label_definitions,
        list_label_assignments,
        list_evidence,
        list_tasks,
        list_candidate_observations,
        list_proposals,
        list_score_components,
        list_import_batches,
        list_import_records,
        list_execution_plans,
        save_label_definition,
        set_label_definition_active,
        save_label_assignment,
        preview_source_file,
        EVIDENCE_TAGS,
        ANTIGEN_CLASSES,
        ANTIGEN_EVIDENCE_TAGS,
        PEPTIDE_CLASSIFICATION_CLASSES,
        SOURCE_TYPES,
        connect,
        harvest_literature,
        run_literature_pipeline,
        queue_literature_candidates,
        extract_literature_candidates,
        save_evidence,
        publish_proposals,
        rollback_change,
        save_proposal,
        search_all_records,
        search_pubmed,
    )

    def publish_approved_changes(arguments: dict[str, Any]) -> Any:
        proposals = arguments.get("proposals", [])
        if not proposals:
            raise PermissionError("publish_change 需要至少一个提案")
        # Do not trust a status string supplied by the model. Resolve every
        # proposal against the persisted review row before publishing it.
        conn = connect()
        verified = []
        try:
            for item in proposals:
                proposal_id = str(item.get("proposal_id", "")).strip()
                if not proposal_id:
                    raise PermissionError("publish_change 必须提供 proposal_id")
                row = conn.execute(
                    "SELECT * FROM field_proposals WHERE proposal_id=? AND run_id=?",
                    (proposal_id, arguments["run_id"]),
                ).fetchone()
                if not row or row["status"] != "approved":
                    raise PermissionError(f"提案 {proposal_id} 尚未经过人工确认")
                try:
                    proposed_value = json.loads(row["proposed_value"])
                except (TypeError, ValueError, json.JSONDecodeError):
                    proposed_value = row["proposed_value"]
                try:
                    evidence_ids = json.loads(row["evidence_ids"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    evidence_ids = []
                verified.append({
                    "proposal_id": proposal_id,
                    "entity_id": row["entity_id"],
                    "field_name": row["field_name"],
                    "proposed_value": proposed_value,
                    "evidence_ids": evidence_ids,
                })
        finally:
            conn.close()
        return publish_proposals(arguments["run_id"], verified, arguments["actor"], arguments["reason"])

    registry = ToolRegistry()
    registry.register(ToolSpec(
        "search_records", "Search local TCR-pMHC observations.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "source": {"type": "string"},
            "limit": {"type": "integer"}, "offset": {"type": "integer"},
            "antigen_class": {"type": "string", "enum": list(ANTIGEN_CLASSES)},
            "antigen_evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(ANTIGEN_EVIDENCE_TAGS)}},
        }, "required": ["query"]},
        lambda a: search_all_records(a["query"], a.get("source", ""), a.get("limit", 100), a.get("offset", 0), a.get("antigen_class", ""), a.get("antigen_evidence_tags", [])),
    ))
    registry.register(ToolSpec(
        "get_pair_group", "Get all local observations linked to one pair key.",
        {"type": "object", "properties": {"pair_key": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["pair_key"]},
        lambda a: get_pair_group(a["pair_key"], a.get("limit", 1000)),
    ))
    registry.register(ToolSpec(
        "compare_observations", "Return all observations for a pair so an Agent can compare source, result and method differences.",
        {"type": "object", "properties": {"pair_key": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["pair_key"]},
        lambda a: {"pair_key": a["pair_key"], "observations": get_pair_group(a["pair_key"], a.get("limit", 1000)), "requires_human_review": True},
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "merge_pair_evidence", "Supplement an approved target with evidence from equivalent same-outcome records; conflicting outcomes remain separate.",
        {"type": "object", "properties": {
            "pair_key": {"type": "string"}, "target_id": {"type": "string"},
            "target_kind": {"type": "string", "enum": ["observation", "imported_record"]},
            "actor": {"type": "string"}, "reason": {"type": "string"},
        }, "required": ["pair_key", "target_id"]},
        lambda a: merge_pair_evidence(
            a["pair_key"], a["target_id"], a.get("target_kind", "observation"),
            a.get("actor", "agent"), a.get("reason", "跨来源相同数据补充真实性证据"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "propose_score_components", "Prepare records and six initial truth-score components for human review.",
        {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]},
        lambda a: {
            "query": a["query"],
            "records": search_all_records(a["query"], limit=a.get("limit", 100)),
            "score_suggestion": {field: 1 for field in (
                "source_traceability", "identity_completeness", "association_certainty",
                "result_fidelity", "method_metadata_completeness", "independent_verification",
            )},
            "rationale": "1 分仅表示待审核初始状态，不表示真实性结论。",
            "requires_human_review": True,
        },
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "get_source_file", "Check a source file and return its local metadata.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda a: get_source_file(a["path"]),
    ))
    registry.register(ToolSpec(
        "get_source_locator", "Resolve the source file, row number, SHA-256 and evidence locator for a record.",
        {"type": "object", "properties": {
            "path": {"type": "string"}, "record_id": {"type": "string"},
            "batch_id": {"type": "string"}, "evidence_id": {"type": "string"},
        }},
        lambda a: get_source_locator(
            a.get("path", ""), a.get("record_id", ""), a.get("batch_id", ""), a.get("evidence_id", ""),
        ),
    ))
    registry.register(ToolSpec(
        "search_literature", "Discover papers across the configured public indexes and persist deduplicated candidates.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}},
            "max_records": {"type": "integer"}, "since": {"type": "string"}, "until": {"type": "string"},
            "continue_search": {"type": "boolean"},
        }, "required": ["query"]},
        lambda a: harvest_literature(
            a["query"], a.get("sources") or ["pubmed", "europepmc", "crossref", "openalex"],
            a.get("max_records", 1000), a.get("since", ""), a.get("until", ""),
            bool(a.get("continue_search", False)),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "literature_pipeline", "Search public indexes, download open-access sources, suggest labels and create a paused extraction task.",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}},
            "data_profile": {"type": "string", "enum": ["peptide_observation", "tcr_pmhc", "evidence", "tumor_antigen"]},
            "processing_mode": {"type": "string", "enum": ["unprocessed", "retry", "all"]},
            "candidate_ids": {"type": "array", "items": {"type": "string"}},
            "max_records": {"type": "integer", "description": "Maximum number of papers to harvest; use 1 for a single-paper request."},
            "create_extraction_task": {"type": "boolean", "description": "Set false to only search/download without preparing an extraction task."},
        }, "required": ["query"]},
        lambda a: run_literature_pipeline(
            a["query"], sources=a.get("sources") or ["pubmed", "europepmc", "crossref", "openalex"],
            data_profile=a.get("data_profile", "peptide_observation"),
            create_extraction_task=bool(a.get("create_extraction_task", True)),
            max_records=int(a.get("max_records", 1000)),
            processing_mode=a.get("processing_mode", "unprocessed"), candidate_ids=a.get("candidate_ids"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "queue_literature", "Move selected or filtered literature candidates into the paper review queue without publishing data.",
        {"type": "object", "properties": {
            "candidate_ids": {"type": "array", "items": {"type": "string"}},
            "actor": {"type": "string"},
        }, "required": ["candidate_ids"]},
        lambda a: {
            "queued_count": queue_literature_candidates(a["candidate_ids"], a.get("actor", "agent")),
            "candidate_ids": [str(item) for item in a["candidate_ids"]],
            "requires_human_review": True,
        },
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "extract_literature", "Extract evidence-backed candidates from literature already placed in the review queue.",
        {"type": "object", "properties": {
            "search_id": {"type": "string"}, "mode": {"type": "string", "enum": ["candidate"]},
            "provider": {"type": "string", "enum": ["openai", "codebestie", "custom", "custom_compatible"]},
            "model": {"type": "string"}, "base_url": {"type": "string"},
            "protocol": {"type": "string", "enum": ["auto", "responses", "chat_completions"]},
            "reasoning_effort": {"type": "string", "enum": ["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"]},
            "limit": {"type": "integer"}, "include_abstract": {"type": "boolean"},
            "retry_errors": {"type": "boolean"}, "retry_skipped": {"type": "boolean"},
            "data_profile": {"type": "string", "enum": ["peptide_observation", "tcr_pmhc", "evidence", "tumor_antigen"]},
            "processing_mode": {"type": "string", "enum": ["unprocessed", "retry", "all"]},
            "candidate_ids": {"type": "array", "items": {"type": "string"}},
        }, "required": ["search_id"]},
        lambda a: extract_literature_candidates(
            a["search_id"], a.get("mode", "candidate"), a.get("provider", "openai"),
            a.get("model") or None, a.get("base_url") or None,
            a.get("protocol") or "auto", a.get("reasoning_effort") or "auto",
            a.get("limit", 100), a.get("include_abstract", False),
            a.get("retry_errors", True), a.get("retry_skipped"),
            data_profile=a.get("data_profile", "peptide_observation"),
            processing_mode=a.get("processing_mode", "unprocessed"),
            candidate_ids=a.get("candidate_ids"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "preview_import", "Preview raw CSV/TSV/XLSX headers and normalized TCR-pMHC fields without writing data.",
        {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}, "mapping": {"type": "object"}, "source_type": {"type": "string", "enum": list(SOURCE_TYPES)}, "journal": {"type": "string"}, "evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(EVIDENCE_TAGS)}}, "antigen_evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(ANTIGEN_EVIDENCE_TAGS)}}}, "required": ["path"]},
        lambda a: preview_source_file(a["path"], a.get("limit", 20), a.get("mapping", {}), a.get("source_type", "database"), a.get("journal", ""), a.get("evidence_tags", []), a.get("antigen_evidence_tags", [])),
    ))
    registry.register(ToolSpec(
        "import_source", "Import a raw CSV/TSV/XLSX into versioned local tables while preserving raw rows.",
        {"type": "object", "properties": {"path": {"type": "string"}, "source_database": {"type": "string"}, "release": {"type": "string"}, "mapping": {"type": "object"}, "source_type": {"type": "string", "enum": list(SOURCE_TYPES)}, "journal": {"type": "string"}, "evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(EVIDENCE_TAGS)}}, "antigen_evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(ANTIGEN_EVIDENCE_TAGS)}}}, "required": ["path"]},
        lambda a: import_source_file(a["path"], a.get("source_database", ""), a.get("release", ""), a.get("mapping", {}), a.get("source_type", "database"), a.get("journal", ""), a.get("evidence_tags", []), a.get("antigen_evidence_tags", [])),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "get_import_review_stats", "Return counts for imported records by review status, source type, journal and evidence tag.",
        {"type": "object", "properties": {"batch_id": {"type": "string"}}},
        lambda a: get_import_review_stats(a.get("batch_id", "")),
    ))
    registry.register(ToolSpec(
        "fetch_article_metadata", "Fetch PubMed metadata for one PMID.",
        {"type": "object", "properties": {"pmid": {"type": "string"}}, "required": ["pmid"]},
        lambda a: fetch_article_metadata(a["pmid"]),
    ))
    registry.register(ToolSpec(
        "list_studies", "List locally stored paper studies, optionally filtered by journal.",
        {"type": "object", "properties": {"journal": {"type": "string"}, "limit": {"type": "integer"}}},
        lambda a: list_studies(a.get("journal", ""), a.get("limit", 500)),
    ))
    registry.register(ToolSpec(
        "list_label_definitions", "List active or historical controlled peptide label definitions.",
        {"type": "object", "properties": {
            "active_only": {"type": "boolean"}, "scope": {"type": "string"},
        }},
        lambda a: list_label_definitions(bool(a.get("active_only", False)), a.get("scope", "")),
    ))
    registry.register(ToolSpec(
        "list_label_assignments", "List current or historical label assignments with evidence strength.",
        {"type": "object", "properties": {
            "subject_type": {"type": "string"}, "subject_id": {"type": "string"},
            "label_key": {"type": "string"}, "review_status": {"type": "string"},
            "current_only": {"type": "boolean"}, "limit": {"type": "integer"},
        }},
        lambda a: list_label_assignments(
            a.get("subject_type", ""), a.get("subject_id", ""), a.get("label_key", ""),
            a.get("review_status", ""), bool(a.get("current_only", True)), int(a.get("limit", 500)),
        ),
    ))
    registry.register(ToolSpec(
        "list_evidence", "List bounded paper/database evidence entries.",
        {"type": "object", "properties": {
            "study_id": {"type": "string"}, "limit": {"type": "integer"}, "offset": {"type": "integer"},
        }},
        lambda a: list_evidence(a.get("study_id", ""), int(a.get("limit", 500)), int(a.get("offset", 0))),
    ))
    registry.register(ToolSpec(
        "list_tasks", "List queued, running, paused and completed Agent tasks.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        lambda a: list_tasks(int(a.get("limit", 100))),
    ))
    registry.register(ToolSpec(
        "list_candidate_observations", "List peptide observations waiting for review.",
        {"type": "object", "properties": {
            "review_status": {"type": "string"}, "study_id": {"type": "string"}, "limit": {"type": "integer"},
        }},
        lambda a: list_candidate_observations(a.get("review_status", ""), a.get("study_id", ""), int(a.get("limit", 500))),
    ))
    registry.register(ToolSpec(
        "list_proposals", "List field proposals for review.",
        {"type": "object", "properties": {"entity_id": {"type": "string"}, "limit": {"type": "integer"}}},
        lambda a: list_proposals(a.get("entity_id", ""), int(a.get("limit", 500))),
    ))
    registry.register(ToolSpec(
        "list_scores", "List truth-score candidates.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        lambda a: list_score_components(int(a.get("limit", 500))),
    ))
    registry.register(ToolSpec(
        "list_import_batches", "List imported file batches.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        lambda a: list_import_batches(int(a.get("limit", 100))),
    ))
    registry.register(ToolSpec(
        "list_import_records", "List rows in one imported batch.",
        {"type": "object", "properties": {
            "batch_id": {"type": "string"}, "limit": {"type": "integer"}, "offset": {"type": "integer"},
        }, "required": ["batch_id"]},
        lambda a: list_import_records(a["batch_id"], int(a.get("limit", 500)), int(a.get("offset", 0))),
    ))
    registry.register(ToolSpec(
        "list_execution_plans", "List saved natural-language execution plans.",
        {"type": "object", "properties": {
            "limit": {"type": "integer"}, "statuses": {"type": "array", "items": {"type": "string"}},
        }},
        lambda a: list_execution_plans(int(a.get("limit", 50)), a.get("statuses")),
    ))
    registry.register(ToolSpec(
        "save_label_definition", "Create or version a controlled label definition; requires human review.",
        {"type": "object", "properties": {
            "label_key": {"type": "string"}, "label_name": {"type": "string"},
            "group_key": {"type": "string"}, "description": {"type": "string"},
            "scope": {"type": "string", "enum": ["peptide", "paper", "both"]},
            "aliases": {"type": "array", "items": {"type": "string"}}, "criteria": {"type": "object"},
            "label_id": {"type": "string"}, "actor": {"type": "string"},
        }, "required": ["label_key", "label_name", "group_key"]},
        lambda a: save_label_definition(
            a["label_key"], a["label_name"], a["group_key"], a.get("description", ""),
            a.get("scope", "peptide"), a.get("aliases", []), a.get("criteria", {}),
            a.get("label_id", ""), a.get("actor", "agent"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "toggle_label_definition", "Enable or disable a controlled label definition; requires human review.",
        {"type": "object", "properties": {
            "label_id": {"type": "string"}, "active": {"type": "boolean"}, "actor": {"type": "string"},
        }, "required": ["label_id", "active"]},
        lambda a: set_label_definition_active(a["label_id"], bool(a["active"]), a.get("actor", "agent")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "save_label_assignment", "Save an evidence-backed label assignment for review.",
        {"type": "object", "properties": {
            "subject_type": {"type": "string"}, "subject_id": {"type": "string"}, "label_key": {"type": "string"},
            "source": {"type": "string"}, "ai_confidence": {"type": "string", "enum": ["weak", "medium", "strong"]},
            "evidence_strength": {"type": "string", "enum": ["weak", "medium", "strong", "unknown"]},
            "locator_status": {"type": "string", "enum": ["fulltext", "supplement", "abstract", "metadata", "missing"]},
            "evidence_ids": {"type": "array", "items": {"type": "string"}}, "locator": {"type": "string"},
            "quote": {"type": "string"}, "rationale": {"type": "string"}, "uncertainty": {"type": "string"},
            "run_id": {"type": "string"}, "reviewer": {"type": "string"},
        }, "required": ["subject_type", "subject_id", "label_key"]},
        lambda a: save_label_assignment(
            a["subject_type"], a["subject_id"], a["label_key"], source=a.get("source", "agent"),
            ai_confidence=a.get("ai_confidence", "medium"), evidence_strength=a.get("evidence_strength", "unknown"),
            locator_status=a.get("locator_status", "missing"), evidence_ids=a.get("evidence_ids", []),
            locator=a.get("locator", ""), quote=a.get("quote", ""), rationale=a.get("rationale", ""),
            uncertainty=a.get("uncertainty", ""), run_id=a.get("run_id", ""), reviewer=a.get("reviewer", ""),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "get_literature_field_status",
        "Return field-level evidence coverage for one literature candidate.",
        {"type": "object", "properties": {
            "candidate_id": {"type": "string"},
            "data_profile": {"type": "string", "enum": ["peptide_observation", "tcr_pmhc", "evidence", "tumor_antigen"]},
        }, "required": ["candidate_id"]},
        lambda a: get_literature_field_status(a["candidate_id"], a.get("data_profile", "peptide_observation")),
    ))
    registry.register(ToolSpec(
        "fetch_article_fulltext", "Read a local PDF/TXT or remote document.",
        {"type": "object", "properties": {"path_or_url": {"type": "string"}, "max_chars": {"type": "integer"}}, "required": ["path_or_url"]},
        lambda a: fetch_article_fulltext(a["path_or_url"], a.get("max_chars", 120000)),
    ))
    registry.register(ToolSpec(
        "open_document", "Open a paper for an Agent session and return page locators without loading the full text into the model.",
        {"type": "object", "properties": {
            "session_id": {"type": "string"}, "path_or_url": {"type": "string"},
        }, "required": ["session_id", "path_or_url"]},
        lambda a: open_document_for_agent(a),
    ))
    registry.register(ToolSpec(
        "read_document", "Read a bounded page range from the currently opened paper and save exact evidence locators.",
        {"type": "object", "properties": {
            "session_id": {"type": "string"}, "path_or_url": {"type": "string"},
            "page_start": {"type": "integer"}, "page_end": {"type": "integer"},
            "max_chars": {"type": "integer"},
        }, "required": ["session_id"]},
        lambda a: read_document_for_agent(a),
    ))
    registry.register(ToolSpec(
        "search_document", "Search the opened paper for peptide, antigen, method, result or classification terms and return bounded evidence snippets.",
        {"type": "object", "properties": {
            "session_id": {"type": "string"}, "query": {"type": "string"},
            "max_chars": {"type": "integer"},
        }, "required": ["session_id", "query"]},
        lambda a: search_document_for_agent(a),
    ))
    registry.register(ToolSpec(
        "search_pubmed", "Search PubMed and return PMID identifiers.",
        {"type": "object", "properties": {"term": {"type": "string"}, "retmax": {"type": "integer"}}, "required": ["term"]},
        lambda a: search_pubmed(a["term"], a.get("retmax", 20)),
    ))
    registry.register(ToolSpec(
        "save_evidence", "Save a located paper/database evidence item with controlled truth-evidence tags.",
        {"type": "object", "properties": {
            "study_id": {"type": "string"}, "evidence_type": {"type": "string"},
            "source_path": {"type": "string"}, "source_url": {"type": "string"},
            "locator": {"type": "string"}, "quote": {"type": "string"},
            "agent_run_id": {"type": "string"},
            "evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(EVIDENCE_TAGS)}},
        }, "required": ["study_id", "evidence_type", "locator", "quote"]},
        lambda a: save_evidence(a["study_id"], a["evidence_type"], a.get("source_path", ""), a.get("source_url", ""), a["locator"], a["quote"], a.get("agent_run_id") or None, a.get("evidence_tags", [])),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "extract_candidate_fields", "Extract evidence-backed peptide observations and related fields from a document and save them for review.",
        {"type": "object", "properties": {
            "path_or_url": {"type": "string"}, "study_id": {"type": "string"},
            "data_profile": {"type": "string", "enum": ["peptide_observation", "tcr_pmhc", "evidence", "tumor_antigen"]},
            "provider": {"type": "string", "enum": ["openai", "codebestie", "custom", "custom_compatible"]},
            "model": {"type": "string"}, "base_url": {"type": "string"},
            "protocol": {"type": "string", "enum": ["auto", "responses", "chat_completions"]},
            "reasoning_effort": {"type": "string", "enum": ["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"]},
            "evidence_tags": {"type": "array", "items": {"type": "string", "enum": list(EVIDENCE_TAGS)}},
        }, "required": ["path_or_url"]},
        lambda a: extract_candidate_fields_from_document(
            a["path_or_url"], a.get("study_id", ""), "candidate",
            a.get("provider") or "openai",
            a.get("model") or None, a.get("base_url") or None,
            a.get("protocol") or "auto",
            evidence_tags=a.get("evidence_tags", []),
            reasoning_effort=a.get("reasoning_effort") or "auto",
            data_profile=a.get("data_profile", "peptide_observation"),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "save_candidate", "Save one field proposal for human review.",
        {"type": "object", "properties": {
            "run_id": {"type": "string"}, "entity_type": {"type": "string"}, "entity_id": {"type": "string"},
            "field_name": {"type": "string"}, "original_value": {}, "proposed_value": {},
            "evidence_ids": {"type": "array"}, "locator": {"type": "string"},
            "rationale": {"type": "string"}, "uncertainty": {"type": "string"},
        }, "required": ["run_id", "entity_type", "entity_id", "field_name", "evidence_ids", "rationale"]},
        lambda a: save_proposal(a["run_id"], a["entity_type"], a["entity_id"], a["field_name"], a.get("original_value"), a.get("proposed_value"), a["evidence_ids"], a["rationale"], a.get("uncertainty", ""), "candidate", a.get("locator", "")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "approve_candidate", "Approve a saved proposal after human review.",
        {"type": "object", "properties": {"proposal_id": {"type": "string"}, "actor": {"type": "string"}, "note": {"type": "string"}}, "required": ["proposal_id", "actor"]},
        lambda a: approve_candidate(a["proposal_id"], a["actor"], a.get("note", "")),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "review_peptide_classification", "Set the human-confirmed primary class for a peptide observation.",
        {"type": "object", "properties": {
            "candidate_id": {"type": "string"},
            "confirmed_class": {"type": "string", "enum": list(PEPTIDE_CLASSIFICATION_CLASSES)},
            "actor": {"type": "string"}, "reason": {"type": "string"},
        }, "required": ["candidate_id", "confirmed_class", "actor"]},
        lambda a: review_candidate_classification(
            a["candidate_id"], a["confirmed_class"], a["actor"], a.get("reason", ""),
        ),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "publish_change", "Publish reviewed observation proposals with audit records.",
        {"type": "object", "properties": {"run_id": {"type": "string"}, "proposals": {"type": "array"}, "actor": {"type": "string"}, "reason": {"type": "string"}}, "required": ["run_id", "proposals", "actor", "reason"]},
        publish_approved_changes,
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "rollback_change", "Rollback the latest audited change for an entity.",
        {"type": "object", "properties": {"entity_type": {"type": "string"}, "entity_id": {"type": "string"}, "actor": {"type": "string"}, "reason": {"type": "string"}}, "required": ["entity_type", "entity_id", "actor", "reason"]},
        lambda a: rollback_change(a["entity_type"], a["entity_id"], a["actor"], a["reason"]),
        requires_review=True,
    ))
    registry.register(ToolSpec(
        "export_review_report", "Export audit tables to CSV files.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda a: export_audit_report(a["path"]),
    ))
    registry.register(ToolSpec(
        "export_database_release", "Export a formal reviewed database release as SQLite, CSV tables and a manifest.",
        {"type": "object", "properties": {"path": {"type": "string"}, "version_label": {"type": "string"}}, "required": ["path"]},
        lambda a: export_database_release(a["path"], a.get("version_label", "")),
        requires_review=True,
    ))
    register_general_agent_tools(registry)
    register_mcp_tools(registry)
    return registry
