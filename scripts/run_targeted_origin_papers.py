"""Run Agent extraction for explicitly selected local source papers."""

from __future__ import annotations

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


TARGET_IDS = [
    "lit_dec364c2b9733c86",  # p53 R175H point-mutation neoepitope
]


def profile() -> dict[str, str]:
    loaded = agent_backend.load_ccswitch_profile()
    if loaded.get("status") != "ok":
        raise RuntimeError(f"CCSwitch profile unavailable: {loaded}")
    for key, env_name in (
        ("provider", "CCSWITCH_PROVIDER"),
        ("model", "CCSWITCH_MODEL"),
        ("base_url", "CCSWITCH_BASE_URL"),
        ("protocol", "CCSWITCH_PROTOCOL"),
        ("reasoning_effort", "CCSWITCH_REASONING_EFFORT"),
        ("api_key", "CCSWITCH_API_KEY"),
    ):
        value = str(loaded.get(key) or "").strip()
        if value:
            os.environ[env_name] = value
    os.environ.setdefault("OPENAI_API_KEY", os.environ.get("CCSWITCH_API_KEY", ""))
    return loaded


def progress(event: dict) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(
        f"[{timestamp}] {event.get('title') or event.get('stage')}: "
        f"{event.get('detail') or ''}",
        flush=True,
    )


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


def main() -> int:
    loaded = profile()
    print(
        "PROFILE "
        + json.dumps(
            {k: loaded.get(k) for k in ("provider", "model", "base_url", "protocol", "reasoning_effort")},
            ensure_ascii=False,
        ),
        flush=True,
    )
    for candidate_id in TARGET_IDS:
        rows = _candidate_rows([candidate_id])
        if not rows:
            print("MISSING_METADATA", candidate_id, flush=True)
            continue
        metadata = rows[0]
        path = _resolve_cached_path(metadata)
        if path is None:
            print("MISSING_FILE", candidate_id, flush=True)
            continue
        study_id = ensure_study(metadata)
        print(f"START {candidate_id} {path}", flush=True)
        started = time.monotonic()
        result = agent_backend.extract_candidate_fields_from_document(
            str(path),
            study_id=study_id,
            mode="candidate",
            provider_name=str(loaded.get("provider") or "codebestie"),
            model=str(loaded.get("model") or "gpt-6-astra"),
            base_url=str(loaded.get("base_url") or "https://api.codebestie.org"),
            protocol=str(loaded.get("protocol") or "responses"),
            reasoning_effort=str(loaded.get("reasoning_effort") or "high"),
            data_profile="peptide_observation",
            progress_callback=progress,
        )
        print(
            "RESULT "
            + json.dumps(
                {
                    "candidate_id": candidate_id,
                    "status": result.get("status"),
                    "run_id": result.get("run_id"),
                    "proposals": len(result.get("proposal_ids") or []),
                    "candidate_observations": len(result.get("candidate_observation_ids") or []),
                    "failures": result.get("model_chunk_failures") or [],
                    "seconds": round(time.monotonic() - started, 1),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
