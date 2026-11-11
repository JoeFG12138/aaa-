"""Explicit tool registry and JSON contracts for the curation Agent.

The model is allowed to propose work, but all data access and mutations go
through this registry.  The registry is intentionally small and serializable
so the same contracts can be used by the desktop UI, batch workers, and an
eventual API service.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable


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
        }, "required": ["query"]},
        lambda a: run_literature_pipeline(
            a["query"], sources=a.get("sources") or ["pubmed", "europepmc", "crossref", "openalex"],
            data_profile=a.get("data_profile", "peptide_observation"), create_extraction_task=True,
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
    return registry
