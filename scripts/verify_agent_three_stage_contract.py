"""Offline end-to-end check for the three-stage peptide Agent contract."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PDF = ROOT / "Chong_2020_noncanonical_peptides_NatCommun.pdf"


def main() -> int:
    if not PDF.is_file():
        raise SystemExit(f"Paper PDF not found: {PDF}")

    with tempfile.TemporaryDirectory(prefix="agent-stage-contract-") as temporary_root:
        (Path(temporary_root) / "data" / "inventory").mkdir(parents=True)
        os.environ["TCR_PMHC_ROOT"] = temporary_root
        # The backend resolves the SQLite path from TCR_PMHC_DATA_ROOT;
        # without this the contract test writes a fixture candidate into the
        # working database.
        os.environ["TCR_PMHC_DATA_ROOT"] = temporary_root
        sys.path.insert(0, str(ROOT / "gui"))
        import agent_backend as backend
        from peptide_classifier import build_feature_text

        calls: list[dict] = []
        sequence_pattern = re.compile(r"(?<![A-Za-z])([ACDEFGHIKLMNPQRSTVWY]{8,30})(?![A-Za-z])")

        def fake_run_agent(*, task_type: str, context: dict, **kwargs) -> dict:
            stage = str(context["extraction_stage"])
            calls.append({
                "stage": stage,
                "instruction": str(context.get("instruction") or ""),
                "context_instruction": str(context.get("instructions") or ""),
            })
            evidence = context["evidence"]
            hit = next(
                (match for item in evidence for match in sequence_pattern.finditer(item["quote"])),
                None,
            )
            if hit is None:
                return {
                    "status": "needs_review", "extraction_stage": stage,
                    "stage_status": "no_supported_data", "stage_note": "test evidence has no sequence",
                    "proposals": [],
                }
            item = next(item for item in evidence if hit.group(1) in item["quote"])
            quote = item["quote"][max(0, hit.start() - 30):hit.end() + 30]
            entity_id = "pep_contract_test"
            stage_fields = {
                "peptide_identity": [
                    ("peptide_sequence", hit.group(1), "Agent found an explicit peptide sequence."),
                ],
                "peptide_context": [
                    ("provisional_class", "unclassified", "Origin remains unclassified in this test."),
                    ("classification_evidence_ids", [item["evidence_id"]], "Evidence ID for origin review."),
                    ("classification_locator", item["locator"], "Origin evidence locator."),
                    ("classification_quote", quote, "Verbatim origin evidence."),
                ],
                "experiment_results": [
                    ("assay", "mass spectrometry", "Agent identified a mass spectrometry assay."),
                ],
            }
            proposals = []
            for field_name, value, rationale in stage_fields[stage]:
                proposals.append({
                    "entity_type": "peptide_observation", "entity_id": entity_id,
                    "field_name": field_name, "proposed_value": value,
                    "evidence_ids": [item["evidence_id"]], "locator": item["locator"],
                    "quote": quote, "rationale": rationale, "uncertainty": "",
                })
            return {
                "status": "candidate", "extraction_stage": stage,
                "stage_status": "extracted", "stage_note": "mock response",
                "proposals": proposals, "label_suggestions": [],
                "score_suggestions": [], "conflicts": [], "needs_review": True,
            }

        backend.run_agent = fake_run_agent
        result = backend.extract_candidate_fields_from_document(
            str(PDF), study_id="TEST:THREE-STAGE-CONTRACT", mode="candidate",
            provider_name="mock", model="offline-contract-test",
            data_profile="peptide_observation",
        )

        expected = ["peptide_identity", "peptide_context", "experiment_results"]
        assert [call["stage"] for call in calls] == expected, calls
        for index, call in enumerate(calls, start=1):
            assert f"第 {index}/3 阶段" in call["instruction"], call
            assert call["instruction"] == call["context_instruction"], call
        assert result.get("proposal_ids"), result
        assert result.get("candidate_observation_ids"), result
        assert [
            stage["stage"]
            for block in result.get("model_stage_summary", [])
            for stage in block.get("stages", [])
        ] == expected, result.get("model_stage_summary")

        conn = backend.connect()
        candidate = conn.execute(
            "SELECT payload_json,evidence_ids,run_id,study_id FROM candidate_observations "
            "WHERE candidate_id=?",
            (result["candidate_observation_ids"][0],),
        ).fetchone()
        conn.close()
        assert candidate is not None
        payload = json.loads(candidate["payload_json"] or "{}")
        conn = backend.connect()
        try:
            material = backend._peptide_origin_agent_material(
                conn, str(candidate["run_id"]), str(candidate["study_id"]),
                str(payload.get("entity_id") or ""),
                str(payload.get("peptide_sequence") or payload.get("peptide") or ""),
                json.loads(candidate["evidence_ids"] or "[]"),
            )
        finally:
            conn.close()
        assert "Agent found an explicit peptide sequence." in material["agent_context"]
        assert "Agent identified a mass spectrometry assay." in material["agent_context"]
        assert "Origin remains unclassified" not in material["agent_context"]
        features = build_feature_text(payload, material["evidence_text"], material["agent_context"])
        assert "agent_intermediate_understanding" in features

        print(json.dumps({
            "status": result.get("status"),
            "stages": [call["stage"] for call in calls],
            "proposal_count": len(result.get("proposal_ids") or []),
            "candidate_count": len(result.get("candidate_observation_ids") or []),
            "agent_intermediate_context_passed_to_classifier": True,
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
