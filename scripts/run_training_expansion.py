"""Extract cached papers that add independent peptide-origin training coverage."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


TARGETS = (
    # APC shared frameshift neoantigen study: explicit HLA-A*24:02-restricted
    # frameshift peptides and long-peptide constructs.
    ("ARCHIVE:lit_pmc12119627", ROOT / "data/raw/literature_cache/PMC12119627.xml"),
    # TP53 R175H neoantigen study: an independent point-mutation source
    # retained in an older packaged cache.  The source is intentionally
    # passed as a file path so the extraction can be resumed without relying
    # on the candidate's current download_status.
    ("ARCHIVE:lit_eaa8a9085157ed70", ROOT / "build/TCR_pMHC_Workbench_final-preserved-runtime/literature_cache/lit_eaa8a9085157ed70.xml"),
    # Phosphopeptide neoantigen study: independent protein-modification source.
    ("ARCHIVE:lit_d744b3a3e244cbdb", ROOT / "data/raw/literature_cache/lit_d744b3a3e244cbdb.pdf"),
    # KRAS G12D study: independent point-mutation source.
    ("ARCHIVE:lit_4c745714ba8351c8", ROOT / "data/raw/literature_cache/lit_4c745714ba8351c8.pdf"),
    # lncPEP study: intended to add an independent noncoding-origin paper.
    ("ARCHIVE:lit_30a628891e92a7b6", ROOT / "data/raw/literature_cache/lit_30a628891e92a7b6.html"),
    # NMD-escape study: explicit frameshift-derived neoantigen evidence.
    ("ARCHIVE:lit_pmc7393139", ROOT / "data/raw/literature_cache/PMC7393139.xml"),
)


def _profile() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        profile = agent_backend.load_ccswitch_profile()
        if profile.get("status") == "ok":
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
                    values[key] = value
    except Exception:
        pass
    if os.getenv("CCSWITCH_API_KEY"):
        os.environ["OPENAI_API_KEY"] = os.environ["CCSWITCH_API_KEY"]
    return values


def progress(event: dict) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(
        f"[{stamp}] {event.get('title') or event.get('stage')}: "
        f"{event.get('detail') or ''}",
        flush=True,
    )


def main() -> int:
    profile = _profile()
    provider = os.getenv("CCSWITCH_PROVIDER") or profile.get("provider") or "codebestie"
    model = os.getenv("CCSWITCH_MODEL") or profile.get("model") or "gpt-6-astra"
    base_url = os.getenv("CCSWITCH_BASE_URL") or profile.get("base_url") or "https://codebestie.org"
    protocol = os.getenv("CCSWITCH_PROTOCOL") or profile.get("protocol") or "responses"
    reasoning = os.getenv("CCSWITCH_REASONING_EFFORT") or profile.get("reasoning_effort") or "none"
    os.environ.setdefault("TCR_PMHC_ENABLE_MODEL_EXTRACTION", "1")
    os.environ.setdefault("TCR_PMHC_AGENT_CHUNK_CHARS", "6000")
    summaries: list[dict] = []
    for study_id, path in TARGETS:
        if not path.is_file():
            summaries.append({"study_id": study_id, "status": "missing", "path": str(path)})
            continue
        started = time.monotonic()
        print(f"\nTRAINING_EXPANSION {study_id} · {path.name}", flush=True)
        try:
            result = agent_backend.extract_candidate_fields_from_document(
                str(path), study_id=study_id, mode="candidate",
                provider_name=provider, model=model, base_url=base_url,
                protocol=protocol, reasoning_effort=reasoning,
                data_profile="peptide_observation", progress_callback=progress,
            )
            summary = {
                "study_id": study_id,
                "status": result.get("status"),
                "run_id": result.get("run_id"),
                "candidate_observations": len(result.get("candidate_observation_ids") or []),
                "failures": result.get("model_chunk_failures") or [],
                "seconds": round(time.monotonic() - started, 1),
            }
        except Exception as exc:
            summary = {
                "study_id": study_id,
                "status": "failed",
                "error": str(exc)[:1200],
                "seconds": round(time.monotonic() - started, 1),
            }
        summaries.append(summary)
        print("TRAINING_EXPANSION_RESULT " + json.dumps(summary, ensure_ascii=False), flush=True)
        if summary.get("status") in {"failed", "paused"}:
            break
    print("TRAINING_EXPANSION_SUMMARY " + json.dumps(summaries, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
