"""Recover the experiment/results stage for a paused peptide extraction run.

The normal three-stage extractor sends one request for the whole paper.  This
utility keeps the completed identity/context stages and submits stage three in
small peptide groups, then writes the merged checkpoint and staged candidates.
It is intentionally resumable and never writes formal observations.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


def _load_saved_api_key() -> None:
    """Reuse the desktop/CCSwitch credential loader without printing secrets."""
    try:
        profile = agent_backend.load_ccswitch_profile()
        if profile.get("status") == "ok":
            values = {
                "CCSWITCH_PROVIDER": profile.get("provider"),
                "CCSWITCH_MODEL": profile.get("model"),
                "CCSWITCH_BASE_URL": profile.get("base_url"),
                "CCSWITCH_PROTOCOL": profile.get("protocol"),
                "CCSWITCH_REASONING_EFFORT": profile.get("reasoning_effort"),
                "CCSWITCH_API_KEY": profile.get("api_key"),
            }
            for name, value in values.items():
                if str(value or "").strip():
                    os.environ[name] = str(value).strip()
    except Exception:
        pass
    switch_key = str(os.getenv("CCSWITCH_API_KEY") or "").strip()
    if switch_key:
        os.environ["OPENAI_API_KEY"] = switch_key
        return
    if os.getenv("OPENAI_API_KEY"):
        return
    try:
        sys.path.insert(0, str(ROOT / "desktop"))
        from PyQt5.QtCore import QSettings
        import tcr_pmhc_desktop as desktop

        settings = QSettings("TCR-pMHC", "Workbench")
        key = desktop._load_saved_api_key(settings)
        if key:
            os.environ["OPENAI_API_KEY"] = key
    except Exception:
        return


def _value(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    text = str(value or "").strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            parsed = json.loads(text)
            return str(parsed or "").strip()
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return text


def _load_evidence(study_id: str, run_id: str) -> list[dict[str, str]]:
    conn = agent_backend.connect()
    try:
        rows = conn.execute(
            "SELECT evidence_id,locator,quote FROM evidence_items "
            "WHERE study_id=? AND agent_run_id=? ORDER BY rowid",
            (study_id, run_id),
        ).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT evidence_id,locator,quote FROM evidence_items "
                "WHERE study_id=? ORDER BY rowid",
                (study_id,),
            ).fetchall()
        return [
            {
                "evidence_id": str(row["evidence_id"] or ""),
                "locator": str(row["locator"] or ""),
                "quote": str(row["quote"] or ""),
            }
            for row in rows
            if str(row["quote"] or "").strip()
        ]
    finally:
        conn.close()


def _compact_stage_entities(stage1: dict[str, Any], stage2: dict[str, Any]) -> list[dict[str, str]]:
    allowed = {
        "peptide", "peptide_sequence", "peptide_length", "peptide_type",
        "source_gene", "source_protein", "original_origin_text",
        "provisional_class", "classification_basis", "classification_confidence",
    }
    by_entity: dict[str, dict[str, str]] = {}
    for stage in (stage1, stage2):
        for item in stage.get("proposals", []) if isinstance(stage, dict) else []:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entity_id") or "").strip()
            field = str(item.get("field_name") or "").strip()
            if not entity_id or field not in allowed:
                continue
            value = _value(item.get("proposed_value"))
            if not value:
                continue
            row = by_entity.setdefault(entity_id, {"entity_id": entity_id})
            # Keep the first sequence and the most recent contextual value.
            if field in {"peptide", "peptide_sequence"}:
                row.setdefault("peptide_sequence", value)
            else:
                row[field] = value[:360]
    return [row for row in by_entity.values() if row.get("peptide_sequence")]


def _checkpoint(run_id: str) -> dict[str, Any]:
    snapshot = agent_backend.get_agent_run_snapshot(run_id, include_events=False)
    output = snapshot.get("output") if isinstance(snapshot, dict) else {}
    return output if isinstance(output, dict) else {}


def _save_stage_checkpoint(run_id: str, output: dict[str, Any], stage3: dict[str, Any]) -> dict[str, Any]:
    checkpoint = output.get("_extraction_checkpoint")
    if not isinstance(checkpoint, dict):
        raise RuntimeError("缺少三阶段检查点")
    blocks = checkpoint.get("completed_blocks")
    if not isinstance(blocks, list) or len(blocks) != 1:
        raise RuntimeError("当前恢复脚本要求一个论文证据上下文")
    block = blocks[0]
    stages = block.get("stages")
    if not isinstance(stages, dict):
        raise RuntimeError("检查点缺少前两阶段结果")
    stages["experiment_results"] = stage3
    block["stages"] = stages
    block["merged_result"] = agent_backend._normalise_agent_output(
        agent_backend._merge_chunk_results(list(stages.values()), [], run_id)
    )
    checkpoint["completed_blocks"] = [block]
    checkpoint["total_blocks"] = 1
    checkpoint["completed_count"] = 1
    checkpoint["session_state"] = {
        "phase": "field_extraction",
        "completed_steps": 3,
        "total_steps": 3,
        "completed_blocks": 1,
        "last_completed_evidence_ids": block.get("evidence_ids") or [],
    }
    agent_backend.save_extraction_checkpoint(run_id, checkpoint)
    return checkpoint


def _progress(event: dict[str, Any]) -> None:
    title = str(event.get("title") or event.get("stage") or "Agent")
    detail = str(event.get("detail") or "")
    print(f"{title}: {detail}", flush=True)


def _existing_child_outputs(parent_run_id: str) -> list[dict[str, Any]]:
    conn = agent_backend.connect()
    try:
        rows = conn.execute(
            "SELECT run_id,status,output_json FROM agent_runs "
            "WHERE parent_run_id=? ORDER BY started_at",
            (parent_run_id,),
        ).fetchall()
    finally:
        conn.close()
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            output = json.loads(str(row["output_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            output = {}
        result.append({
            "run_id": str(row["run_id"] or ""),
            "status": str(row["status"] or ""),
            "output": output if isinstance(output, dict) else {},
        })
    return result


def recover(run_id: str, group_size: int = 2, reuse_children: bool = False) -> dict[str, Any]:
    _load_saved_api_key()
    output = _checkpoint(run_id)
    checkpoint = output.get("_extraction_checkpoint") or {}
    blocks = checkpoint.get("completed_blocks") or []
    if len(blocks) != 1:
        raise RuntimeError("只支持单个论文证据上下文")
    stages = blocks[0].get("stages") or {}
    stage1 = stages.get("peptide_identity") or {}
    stage2 = stages.get("peptide_context") or {}
    entities = _compact_stage_entities(stage1, stage2)
    if not entities:
        raise RuntimeError("前两阶段没有可关联的肽实体")
    study_id = str(_snapshot_field(run_id, "input_scope") or "").strip()
    if not study_id:
        raise RuntimeError("运行记录缺少 study_id")
    evidence = _load_evidence(study_id, run_id)
    if not evidence:
        raise RuntimeError("没有可用原文证据")

    # A small request is more reliable through the relay than replaying the
    # entire paper stage. Keep the original run and its audit trail.
    group_size = max(1, min(int(group_size or 2), 3))
    groups = [entities[index:index + group_size] for index in range(0, len(entities), group_size)]
    children = _existing_child_outputs(run_id) if reuse_children else []
    stage_results: list[dict[str, Any]] = []
    for index, group in enumerate(groups, start=1):
        # Child runs are ordered exactly like the groups. Reuse both successful
        # non-empty responses and explicit no_supported_data responses.
        if index <= len(children):
            child = children[index - 1]
            child_output = child.get("output") if isinstance(child, dict) else {}
            if str(child.get("status") or "").lower() == "completed" and isinstance(child_output, dict):
                cached = agent_backend._normalise_agent_output(child_output)
                cached.setdefault("extraction_stage", "experiment_results")
                cached.setdefault("stage_status", "extracted" if cached.get("proposals") else "no_supported_data")
                cached.setdefault("stage_note", "复用已完成的小组会话结果")
                stage_results.append(cached)
                print(f"stage 3 group {index}/{len(groups)}: reuse {child.get('run_id')}", flush=True)
                continue
        stage_evidence, paper_context = agent_backend._stage_entity_evidence(
            evidence, group, max_chars=1300,
        )
        context = {
            "scope": study_id,
            "study_id": study_id,
            "data_profile": "peptide_observation",
            "peptide_extraction_only": True,
            "evidence": stage_evidence,
            "paper_context": paper_context[:1600],
            "extraction_stage": "experiment_results",
            "extraction_stage_number": 3,
            "extraction_stage_label": "提取实验与结果",
            "extraction_stage_fields": [
                "assay", "assay_method", "experiment", "binding_outcome_as_reported",
                "binding_affinity", "immunogenicity_result", "functional_result",
                "cytotoxicity_result", "evidence_tags",
            ],
            "prior_stage_proposals": group,
            "known_peptide_entities": [item["entity_id"] for item in group],
            "parent_run_id": run_id,
            "instruction": (
                "Return JSON only for the existing peptide entities in prior_stage_proposals. "
                "This is fixed stage 3/3: extract only directly reported assay, experiment, "
                "binding_outcome_as_reported, binding_affinity, immunogenicity_result, "
                "functional_result and cytotoxicity_result. Reuse each entity_id. Use only the "
                "supplied evidence_id and locator; omit unsupported fields. Each proposal must "
                "include entity_type, entity_id, field_name, proposed_value, evidence_ids, "
                "locator, quote, rationale and uncertainty. Return extraction_stage, "
                "stage_status, stage_note, proposals, label_suggestions, score_suggestions, "
                "conflicts and needs_review. Keep the response concise."
            ),
            "instructions": "只提取已有肽实体的实验和结果字段；证据不足时省略字段。",
        }
        print(f"stage 3 group {index}/{len(groups)}: {len(group)} peptides", flush=True)
        result = agent_backend.run_agent(
            "extract_candidate_fields", context, mode="candidate",
            provider_name="codebestie", model="gpt-6-astra",
            base_url="https://api.codebestie.org",
            protocol="chat_completions", reasoning_effort="low",
            progress_callback=_progress, allow_runtime_tools=False,
            persist_result=False, document_mode=False, max_tool_rounds=1,
            defer_finish=True,
        )
        child_run_id = str(result.get("run_id") or "") if isinstance(result, dict) else ""
        if not isinstance(result, dict) or result.get("status") in {"failed", "paused", "cancelled"}:
            if child_run_id:
                agent_backend.finish_run(child_run_id, "failed", result, str((result or {}).get("error") or "stage 3 request failed"))
            raise RuntimeError(str((result or {}).get("error") or (result or {}).get("message") or "阶段 3 请求未完成"))
        result = agent_backend._normalise_agent_output(result)
        if child_run_id:
            agent_backend.finish_run(child_run_id, "completed", result)
        # Rebind omitted/regenerated IDs by exact sequence.
        by_sequence = {
            "".join(str(item.get("peptide_sequence") or "").split()).upper(): item["entity_id"]
            for item in group
        }
        for proposal in result.get("proposals", []) if isinstance(result.get("proposals"), list) else []:
            if not isinstance(proposal, dict):
                continue
            sequence = "".join(_value(proposal.get("proposed_value")) .split()).upper()
            if sequence in by_sequence and not str(proposal.get("entity_id") or "").strip():
                proposal["entity_id"] = by_sequence[sequence]
        agent_backend._fill_missing_proposal_entities(result, context)
        stage_results.append(result)

    stage3 = agent_backend._normalise_agent_output(
        agent_backend._merge_chunk_results(stage_results, [], run_id)
    )
    stage3.update({
        "extraction_stage": "experiment_results",
        "stage_status": "extracted" if stage3.get("proposals") else "no_supported_data",
        "stage_note": f"按 {len(groups)} 个小组恢复完成",
    })
    updated_checkpoint = _save_stage_checkpoint(run_id, output, stage3)
    merged = agent_backend._normalise_agent_output(
        agent_backend._merge_chunk_results(
            [stages.get("peptide_identity") or {}, stages.get("peptide_context") or {}, stage3],
            [], run_id,
        )
    )
    merged["status"] = "candidate"
    merged["needs_review"] = True
    merged["run_id"] = run_id
    merged["_extraction_checkpoint"] = updated_checkpoint
    merged["model_used"] = True
    merged["model_chunked"] = True
    merged["model_chunk_count"] = 1
    merged["model_completed_chunk_count"] = 1
    merged["model_stage_summary"] = [
        {
            "evidence_ids": blocks[0].get("evidence_ids") or [],
            "stages": [
                {"stage": key, "status": str(value.get("stage_status") or "extracted"),
                 "proposal_count": len(value.get("proposals") or [])}
                for key, value in updated_checkpoint["completed_blocks"][0]["stages"].items()
                if isinstance(value, dict)
            ],
        }
    ]
    merged["proposal_ids"] = agent_backend.save_agent_proposals(merged, run_id)
    candidate_ids = agent_backend.stage_candidate_observations(
        run_id, study_id, merged.get("proposals", []), data_profile="peptide_observation",
    )
    merged.pop("_extraction_checkpoint", None)
    merged["candidate_observation_ids"] = candidate_ids
    # Finish only after staging so the durable run summary and the review table
    # report the same candidate IDs.
    agent_backend.finish_run(run_id, "completed", merged)
    agent_backend._finish_document_task(run_id, "completed", "")
    return {
        "run_id": run_id,
        "study_id": study_id,
        "entities": len(entities),
        "groups": len(groups),
        "stage3_proposals": len(stage3.get("proposals") or []),
        "total_proposals": len(merged.get("proposal_ids") or []),
        "candidate_observations": len(candidate_ids),
    }


def _snapshot_field(run_id: str, key: str) -> Any:
    snapshot = agent_backend.get_agent_run_snapshot(run_id, include_events=False)
    return snapshot.get(key) if isinstance(snapshot, dict) else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id")
    parser.add_argument("--group-size", type=int, default=2)
    parser.add_argument("--reuse-children", action="store_true")
    args = parser.parse_args()
    result = recover(args.run_id, args.group_size, args.reuse_children)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
