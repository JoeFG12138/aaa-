from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
sys.path.insert(0, str(ROOT / "desktop"))

from PyQt5.QtCore import QSettings

import tcr_pmhc_desktop as desktop
import agent_backend


PDF = ROOT / "Chong_2020_noncanonical_peptides_NatCommun.pdf"
STUDY_ID = "PMID:32157095"


def progress(event: dict) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    title = str(event.get("title") or event.get("stage") or "Agent")
    detail = str(event.get("detail") or "")
    print(f"[{timestamp}] {title}: {detail}", flush=True)


def ensure_study() -> None:
    conn = agent_backend.connect()
    conn.execute(
        "INSERT INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(study_id) DO UPDATE SET "
        "doi=excluded.doi,title=excluded.title,journal=excluded.journal,year=excluded.year,"
        "source_url=excluded.source_url,updated_at=excluded.updated_at",
        (
            STUDY_ID,
            "32157095",
            "10.1038/s41467-020-14968-9",
            "Integrated proteogenomic deep sequencing and analytics accurately identify non-canonical peptides in tumor immunopeptidomes",
            "Nature Communications",
            "2020",
            "https://pubmed.ncbi.nlm.nih.gov/32157095/",
            "metadata",
            agent_backend.utc_now(),
        ),
    )
    conn.commit()
    conn.close()


def main() -> int:
    settings = QSettings("TCR-pMHC", "Workbench")
    key = desktop._load_saved_api_key(settings) or os.getenv("OPENAI_API_KEY", "")
    if not key:
        print("No saved CodeBestie API key is available in this Windows user profile.", flush=True)
        return 2
    # The desktop launcher places the decrypted key in the process environment
    # before it starts the Agent.  This standalone verification script must do
    # the same so agent_backend's provider client can authenticate.  Never
    # print or persist the value.
    os.environ["OPENAI_API_KEY"] = key
    if not PDF.is_file():
        print(f"Paper PDF not found: {PDF}", flush=True)
        return 2

    ensure_study()
    started = time.monotonic()
    resume_run_id = os.getenv("TCR_PMHC_RESUME_RUN_ID", "").strip() or None
    print(
        "Resuming saved three-stage Agent extraction." if resume_run_id
        else "Starting one real three-stage Agent extraction; API key is not displayed.",
        flush=True,
    )
    try:
        result = agent_backend.extract_candidate_fields_from_document(
            str(PDF),
            study_id=STUDY_ID,
            mode="candidate",
            provider_name="codebestie",
            model=os.getenv("TCR_PMHC_AGENT_MODEL", "gpt-6-luna"),
            base_url="https://codebestie.org",
            protocol="chat_completions",
            reasoning_effort="none",
            data_profile="peptide_observation",
            progress_callback=progress,
            resume_run_id=resume_run_id,
        )
    except Exception as exc:
        print(f"Extraction failed after {time.monotonic() - started:.1f}s: {exc}", flush=True)
        return 1

    summary = {
        "status": result.get("status", "completed"),
        "run_id": result.get("run_id", ""),
        "proposals": len(result.get("proposal_ids") or []),
        "candidate_observations": len(result.get("candidate_observation_ids") or []),
        "duration_seconds": round(time.monotonic() - started, 1),
        "model_chunk_failures": result.get("model_chunk_failures") or [],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    classifier = agent_backend.get_peptide_origin_classifier_status()
    print("CLASSIFIER_STATUS " + json.dumps({
        "model": classifier.get("model"),
        "readiness": classifier.get("readiness"),
        "diagnostics": classifier.get("diagnostics"),
    }, ensure_ascii=False, default=str), flush=True)
    if classifier.get("readiness", {}).get("ready"):
        trained = agent_backend.train_peptide_origin_classifier()
        print("TRAINING_RESULT " + json.dumps(trained, ensure_ascii=False, default=str), flush=True)
    return 0 if result.get("status") not in {"failed", "paused", "cancelled"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
