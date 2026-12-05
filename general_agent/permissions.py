"""Tool permission profiles for the general Agent."""

from __future__ import annotations

import hashlib
import json
from typing import Any

AUTO_TOOL_NAMES = {
    "load_skill",
    "recall_memory",
    "list_memories",
    "list_skill_versions",
    "list_delegations",
    "list_snapshots",
    "list_directory",
    "read_file",
    "search_files",
    "web_search",
    "web_fetch",
    "read_spreadsheet",
    "read_docx",
    "peptide_quick_search",
    "search_peptides_fulltext",
    "verify_peptide_evidence",
    "classifier_status_tool",
    "evaluate_domain_agent",
    "list_entity_observations",
    "diff_entity_across_studies",
}

APPROVAL_TOOL_NAMES = {
    "remember",
    "forget_memory",
    "publish_skill",
    "activate_skill_version",
    "delegate_to_agents",
    "write_file",
    "apply_patch",
    "move_file",
    "delete_file",
    "undo_last_change",
    "run_python_script",
    "run_tests",
    "execute_command",
    "generate_report",
    "export_xlsx",
    "render_chart",
    "export_pdf",
    "peptide_literature_pipeline",
}

# MCP servers marked auto_approve register their tools here at runtime.  They
# are still bound to one run by tool_signature(), so consent cannot be reused.
_AUTO_EXTRA_TOOL_NAMES: set[str] = set()
_MCP_EXTRA_LEVELS: dict[str, str] = {}


def register_runtime_tools(names: list[str] | set[str], *, auto_approve: bool = False,
                           level: str = "L2") -> None:
    """Register dynamically discovered tools (currently MCP) for this process."""
    for raw in names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        if auto_approve:
            _AUTO_EXTRA_TOOL_NAMES.add(name)
        else:
            _AUTO_EXTRA_TOOL_NAMES.discard(name)
        _MCP_EXTRA_LEVELS[name] = str(level or "L2")


PERMISSION_LEVELS = {
    "load_skill": "L0",
    "recall_memory": "L0",
    "list_memories": "L0",
    "list_skill_versions": "L0",
    "list_delegations": "L0",
    "remember": "L1",
    "forget_memory": "L1",
    "publish_skill": "L1",
    "activate_skill_version": "L1",
    "delegate_to_agents": "L2",
    "list_snapshots": "L0",
    "list_directory": "L0",
    "read_file": "L0",
    "search_files": "L0",
    "web_search": "L0",
    "web_fetch": "L0",
    "read_spreadsheet": "L0",
    "read_docx": "L0",
    "peptide_quick_search": "L0",
    "search_peptides_fulltext": "L0",
    "verify_peptide_evidence": "L0",
    "classifier_status_tool": "L0",
    "evaluate_domain_agent": "L0",
    "list_entity_observations": "L0",
    "diff_entity_across_studies": "L0",
    "write_file": "L1",
    "apply_patch": "L1",
    "move_file": "L1",
    "delete_file": "L3",
    "undo_last_change": "L1",
    "generate_report": "L1",
    "export_xlsx": "L1",
    "render_chart": "L1",
    "export_pdf": "L1",
    "run_python_script": "L2",
    "run_tests": "L2",
    "execute_command": "L3",
    "peptide_literature_pipeline": "L3",
}


def tool_signature(name: str, arguments: dict[str, Any] | None, scope: str = "") -> str:
    """Create a one-shot approval signature for one concrete tool call.

    ``scope`` is normally the run ID.  Binding the signature to one run means
    an approval recorded earlier cannot be replayed by a later run even when
    the tool arguments are identical.
    """
    payload = json.dumps(
        {"name": str(name or ""), "arguments": arguments or {}, "scope": str(scope or "")},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def permission_level(name: str) -> str:
    key = str(name or "")
    return PERMISSION_LEVELS.get(key) or _MCP_EXTRA_LEVELS.get(key, "L3")


def requires_approval(name: str) -> bool:
    key = str(name or "")
    return key not in AUTO_TOOL_NAMES and key not in _AUTO_EXTRA_TOOL_NAMES
