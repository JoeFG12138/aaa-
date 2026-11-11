"""Run real three-stage peptide extraction on selected cached papers.

The script is intentionally sequential: CodeBestie exposes one shared account
request budget, and each paper has a durable Agent checkpoint in the current
curation database. It never prints the API key.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "build" / "TCR_pMHC_Workbench_extraction_view-preserved-runtime"
ARCHIVE_DB = ARCHIVE / "gui_curation.sqlite"
CACHE = ARCHIVE / "literature_cache"
sys.path.insert(0, str(ROOT / "gui"))

import agent_backend


PAPER_IDS = [
    "lit_61048e18b7a173bd",  # noncanonical HLA-I ligands
    "lit_6d3140df8d43a396",  # KRAS G12V neoepitopes
    "lit_7edddbbfadd918e7",  # non-genetic amino-acid substitution
    "lit_5e5e225a308b96a2",  # TOFIMS canonical/noncanonical ligands
    "lit_e4b128d8aba442de",  # explicit frameshift examples in a source review
]


def progress(event: dict) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    title = str(event.get("title") or event.get("stage") or "Agent")
    detail = str(event.get("detail") or "")
    print(f"[{timestamp}] {title}: {detail}", flush=True)


def archive_metadata(candidate_id: str) -> dict:
    import sqlite3

    conn = sqlite3.connect(str(ARCHIVE_DB))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT candidate_id,pmid,doi,title,journal,year FROM literature_candidates WHERE candidate_id=?",
        (candidate_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else {}


def ensure_study(metadata: dict) -> str:
    candidate_id = str(metadata.get("candidate_id") or "")
    study_id = f"ARCHIVE:{candidate_id}"
    conn = agent_backend.connect()
    conn.execute(
        "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(study_id) DO UPDATE SET "
        "pmid=excluded.pmid,doi=excluded.doi,title=excluded.title,journal=excluded.journal,"
        "year=excluded.year,source_url=excluded.source_url,updated_at=excluded.updated_at",
        (
            study_id,
            str(metadata.get("pmid") or ""),
            str(metadata.get("doi") or ""),
            str(metadata.get("title") or candidate_id),
            str(metadata.get("journal") or ""),
            str(metadata.get("year") or ""),
            f"archive://{candidate_id}",
            "metadata",
            agent_backend.utc_now(),
        ),
    )
    conn.commit()
    conn.close()
    return study_id


def main() -> int:
    model = os.getenv("TCR_PMHC_AGENT_MODEL", "gpt-5.6-sol")
    chunk_chars = os.getenv("TCR_PMHC_AGENT_CHUNK_CHARS", "6000")
    os.environ["TCR_PMHC_AGENT_CHUNK_CHARS"] = chunk_chars
    os.environ.setdefault("TCR_PMHC_ENABLE_MODEL_EXTRACTION", "1")
    summaries = []
    for index, candidate_id in enumerate(PAPER_IDS, start=1):
        metadata = archive_metadata(candidate_id)
        pdf = CACHE / f"{candidate_id}.pdf"
        if not metadata or not pdf.is_file():
            summaries.append({"candidate_id": candidate_id, "status": "missing"})
            continue
        study_id = ensure_study(metadata)
        resume_run_id = os.getenv("TCR_PMHC_RESUME_RUN_ID", "").strip() or None
        print(
            f"\n[{index}/{len(PAPER_IDS)}] {metadata.get('title', candidate_id)} "
            f"· model={model} · context={chunk_chars} chars",
            flush=True,
        )
        started = time.monotonic()
        try:
            result = agent_backend.extract_candidate_fields_from_document(
                str(pdf),
                study_id=study_id,
                mode="candidate",
                provider_name="codebestie",
                model=model,
                base_url="https://codebestie.org",
                protocol="chat_completions",
                reasoning_effort="none",
                data_profile="peptide_observation",
                progress_callback=progress,
                resume_run_id=resume_run_id if index == 1 else None,
            )
            summary = {
                "candidate_id": candidate_id,
                "study_id": study_id,
                "status": result.get("status"),
                "run_id": result.get("run_id"),
                "proposals": len(result.get("proposal_ids") or []),
                "candidate_observations": len(result.get("candidate_observation_ids") or []),
                "failures": result.get("model_chunk_failures") or [],
                "seconds": round(time.monotonic() - started, 1),
            }
        except Exception as exc:
            summary = {
                "candidate_id": candidate_id,
                "study_id": study_id,
                "status": "failed",
                "error": str(exc)[:1200],
                "seconds": round(time.monotonic() - started, 1),
            }
        summaries.append(summary)
        print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
        if summary.get("status") in {"failed", "paused"}:
            print("停止后续论文：当前论文未完成，证据和检查点已保留。", flush=True)
            break
    print("BATCH_SUMMARY " + json.dumps(summaries, ensure_ascii=False, indent=2), flush=True)
    status = agent_backend.get_peptide_origin_classifier_status()
    print("CLASSIFIER_STATUS " + json.dumps({
        "model": status.get("model"),
        "readiness": status.get("readiness"),
        "diagnostics": status.get("diagnostics"),
    }, ensure_ascii=False, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
