"""Run the existing document Agent Harness on selected cached papers.

This is an evaluation/collection utility.  It deliberately uses the existing
read-only paper tools and the same curation database as the desktop workflow;
it does not publish observations or change classifier rules.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
sys.path.insert(0, str(ROOT / "scripts"))

import agent_backend
from run_agent_training_batch_v2 import _candidate_rows, _resolve_cached_path


def progress(event: dict) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    title = str(event.get("title") or event.get("stage") or "Agent")
    detail = str(event.get("detail") or "")
    print(f"[{stamp}] {title}: {detail}", flush=True)


def load_profile() -> dict:
    profile = agent_backend.load_ccswitch_profile()
    if profile.get("status") != "ok":
        raise RuntimeError(f"CCSwitch profile unavailable: {profile.get('message') or profile.get('status')}")
    for key, env_name in (
        ("provider", "CCSWITCH_PROVIDER"),
        ("model", "CCSWITCH_MODEL"),
        ("base_url", "CCSWITCH_BASE_URL"),
        ("protocol", "CCSWITCH_PROTOCOL"),
        ("reasoning_effort", "CCSWITCH_REASONING_EFFORT"),
        ("api_key", "CCSWITCH_API_KEY"),
    ):
        value = str(profile.get(key) or "").strip()
        if value:
            os.environ[env_name] = value
    if os.getenv("CCSWITCH_API_KEY"):
        os.environ["OPENAI_API_KEY"] = os.environ["CCSWITCH_API_KEY"]
    return profile


def ensure_study(metadata: dict) -> str:
    study_id = f"ARCHIVE:{metadata['candidate_id']}"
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
            str(metadata.get("title") or metadata["candidate_id"]),
            str(metadata.get("journal") or ""),
            str(metadata.get("year") or ""),
            f"archive://{metadata['candidate_id']}",
            "metadata",
            agent_backend.utc_now(),
        ),
    )
    conn.commit()
    conn.close()
    return study_id


def save_pages(document: dict, study_id: str, run_id: str, source: str) -> list[dict]:
    evidence: list[dict] = []
    for page in document.get("pages", []):
        text = str(page.get("text") or "")
        if not text.strip():
            continue
        locator = str(page.get("locator") or "document")
        for offset in range(0, len(text), 8000):
            quote = text[offset:offset + 8000]
            if not quote.strip():
                continue
            item_locator = f"{locator}; characters {offset + 1}-{offset + len(quote)}"
            evidence_id = agent_backend.save_evidence(
                study_id,
                "paper_page",
                source_path=source,
                locator=item_locator,
                quote=quote,
                agent_run_id=run_id,
            )
            evidence.append({"evidence_id": evidence_id, "locator": item_locator, "quote": quote})
    return evidence


def run_one(candidate_id: str, profile: dict) -> dict:
    rows = _candidate_rows([candidate_id])
    if not rows:
        return {"candidate_id": candidate_id, "status": "missing_metadata"}
    metadata = rows[0]
    path = _resolve_cached_path(metadata)
    if path is None:
        return {"candidate_id": candidate_id, "status": "missing_file"}
    study_id = ensure_study(metadata)
    provider = str(profile.get("provider") or "codebestie")
    model = str(profile.get("model") or "gpt-6-astra")
    base_url = str(profile.get("base_url") or "https://codebestie.org")
    protocol = str(profile.get("protocol") or "responses")
    reasoning = str(profile.get("reasoning_effort") or "none")
    run_id = agent_backend.create_run(
        "extract_candidate_fields", "candidate", provider, model, study_id,
        data_profile="peptide_observation", phase="document_reading",
    )
    agent_backend._ensure_document_task(
        run_id, str(path), study_id, "candidate", provider, model,
        "peptide_observation", base_url, protocol, reasoning,
    )
    started = time.monotonic()
    print(f"\nFULL_DOCUMENT_AGENT {candidate_id} · {path.name} · run={run_id}", flush=True)
    try:
        document = agent_backend.fetch_article_fulltext(str(path), max_chars=None)
        evidence = save_pages(document, study_id, run_id, str(path))
        print(f"EVIDENCE_SAVED {len(evidence)} pages_or_chunks", flush=True)
        result = agent_backend._run_document_agent_extraction(
            evidence=evidence,
            study_id=study_id,
            source_reference=str(metadata.get("pmid") or metadata.get("doi") or candidate_id),
            resolved_reference=str(path),
            run_id=run_id,
            provider_name=provider,
            model=model,
            base_url=base_url,
            protocol=protocol,
            reasoning_effort=reasoning,
            profile=agent_backend.literature_data_profile("peptide_observation"),
            progress_callback=progress,
        )
        result["proposal_ids"] = agent_backend.save_agent_proposals(result, run_id)
        result["candidate_observation_ids"] = agent_backend.stage_candidate_observations(
            run_id, study_id, result.get("proposals") or [], data_profile="peptide_observation",
        )
        status = str(result.get("status") or "candidate").lower()
        final_status = "paused" if status == "paused" else "completed"
        agent_backend.finish_run(run_id, final_status, result)
        agent_backend._finish_document_task(run_id, final_status, "")
        summary = {
            "candidate_id": candidate_id,
            "study_id": study_id,
            "run_id": run_id,
            "status": final_status,
            "evidence": len(evidence),
            "proposals": len(result.get("proposal_ids") or []),
            "candidate_observations": len(result.get("candidate_observation_ids") or []),
            "seconds": round(time.monotonic() - started, 1),
        }
        print("FULL_DOCUMENT_RESULT " + json.dumps(summary, ensure_ascii=False), flush=True)
        for proposal in (result.get("proposals") or [])[:20]:
            print("PROPOSAL " + json.dumps(proposal, ensure_ascii=False), flush=True)
        return summary
    except Exception as exc:
        message = str(exc)[:2000]
        agent_backend.finish_run(run_id, "failed", {"run_id": run_id}, message)
        agent_backend._finish_document_task(run_id, "failed", message)
        summary = {
            "candidate_id": candidate_id,
            "study_id": study_id,
            "run_id": run_id,
            "status": "failed",
            "error": message,
            "seconds": round(time.monotonic() - started, 1),
        }
        print("FULL_DOCUMENT_RESULT " + json.dumps(summary, ensure_ascii=False), flush=True)
        return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate_ids", nargs="+")
    args = parser.parse_args()
    profile = load_profile()
    results = [run_one(candidate_id, profile) for candidate_id in args.candidate_ids]
    print("FULL_DOCUMENT_SUMMARY " + json.dumps(results, ensure_ascii=False, indent=2), flush=True)
    return 0 if all(item.get("status") == "completed" for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
