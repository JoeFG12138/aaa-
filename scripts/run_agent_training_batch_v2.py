"""Extract peptide observations from selected downloaded literature candidates.

The batch is sequential and resumable.  It uses the same Agent Harness entry
point as the desktop workflow, but resolves each paper from the database's
actual downloaded_path so papers from older packaged versions are still usable.
"""

from __future__ import annotations

import json
import os
import sys
import time
import argparse
from datetime import datetime
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


def _configure_console_encoding() -> None:
    """Keep batch progress logging from aborting on Windows' legacy code page."""
    for stream in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _load_saved_api_key() -> None:
    """Load the desktop's encrypted key without ever printing or persisting it."""
    # CCSwitch's normal "direct" mode stores the active Codex profile in its
    # own SQLite database/config.toml instead of exporting environment
    # variables. Import the same read-only profile used by the desktop so a
    # new batch automatically follows the profile selected in CCSwitch.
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
        # Environment variables and the encrypted workbench key remain valid
        # fallbacks when CCSwitch is closed or its database is unavailable.
        pass
    # CCSwitch normally exports the OpenAI-compatible profile under its own
    # prefix.  Prefer it over a stale OPENAI_API_KEY so switching profiles
    # actually changes the key used by this process.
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
        has_saved_key = bool(settings.value("agent/api_key_dpapi", ""))
        key = desktop._load_saved_api_key(settings)
        if key:
            os.environ["OPENAI_API_KEY"] = key
        elif has_saved_key:
            # A DPAPI value can survive a profile/machine change while no
            # longer being decryptable by the current Windows account.  Keep
            # this distinct from an actually missing key so batch logs tell
            # the user to re-apply credentials instead of blaming the API.
            os.environ["TCR_PMHC_KEY_LOAD_FAILED"] = "saved_key_unprotect_failed"
    except Exception as exc:
        # Do not print the exception: it can contain provider configuration.
        # Keep a diagnostic flag for callers/tests without exposing credentials.
        os.environ["TCR_PMHC_KEY_LOAD_FAILED"] = type(exc).__name__
        return


@lru_cache(maxsize=1)
def _cache_roots() -> tuple[Path, ...]:
    """Search current and older packaged caches by candidate filename only."""
    roots: list[Path] = [ROOT / "data" / "raw" / "literature_cache"]
    roots.extend(ROOT.glob("build/*/literature_cache"))
    roots.extend(ROOT.glob("dist*/**/literature_cache"))
    roots.extend(ROOT.glob("pool_*/literature_cache"))
    roots.extend(ROOT.glob("temp_*/literature_cache"))
    seen: set[str] = set()
    result: list[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            resolved = root
        key = str(resolved).lower()
        if key not in seen and resolved.is_dir():
            seen.add(key)
            result.append(resolved)
    return tuple(result)


@lru_cache(maxsize=1)
def _cache_index() -> dict[str, Path]:
    """Index cache basenames once; old builds use stable candidate filenames."""
    index: dict[str, Path] = {}
    for root in _cache_roots():
        try:
            for path in root.iterdir():
                if path.is_file():
                    index.setdefault(path.name.lower(), path)
        except OSError:
            continue
    return index


def _resolve_cached_path(metadata: dict) -> Path | None:
    """Resolve a database path moved by a frozen build, validating its bytes."""
    stored_text = str(metadata.get("downloaded_path") or "").strip()
    stored = Path(stored_text) if stored_text else None
    candidates: list[Path] = []
    if stored is not None:
        candidates.append(stored)
        indexed = _cache_index().get(stored.name.lower())
        if indexed is not None:
            candidates.append(indexed)
    candidate_id = str(metadata.get("candidate_id") or "").strip()
    if candidate_id and not candidates:
        prefix = candidate_id.lower() + "."
        candidates.extend(path for name, path in _cache_index().items() if name.startswith(prefix))
    expected_size = int(metadata.get("downloaded_bytes") or 0)
    expected_sha = str(metadata.get("downloaded_sha256") or "").strip().lower()
    seen: set[str] = set()
    for path in candidates:
        try:
            path = path.resolve()
            key = str(path).lower()
            if key in seen or not path.is_file() or (expected_size and path.stat().st_size != expected_size):
                continue
            seen.add(key)
            if expected_sha:
                import hashlib
                if hashlib.sha256(path.read_bytes()).hexdigest().lower() != expected_sha:
                    continue
            return path
        except (OSError, ValueError):
            continue
    return None


def progress(event: dict) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    title = str(event.get("title") or event.get("stage") or "Agent")
    detail = str(event.get("detail") or "")
    print(f"[{stamp}] {title}: {detail}", flush=True)


def _candidate_rows(ids: list[str]) -> list[dict]:
    conn = agent_backend.connect()
    try:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT candidate_id,pmid,doi,title,journal,year,downloaded_path,downloaded_sha256,"
            f"downloaded_bytes,download_status,extraction_status FROM literature_candidates "
            f"WHERE candidate_id IN ({placeholders})",
            tuple(ids),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _ensure_study(metadata: dict) -> str:
    candidate_id = str(metadata.get("candidate_id") or "")
    study_id = f"ARCHIVE:{candidate_id}"
    conn = agent_backend.connect()
    try:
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
    finally:
        conn.close()
    return study_id


def _already_completed(candidate_id: str) -> bool:
    study_id = f"ARCHIVE:{candidate_id}"
    conn = agent_backend.connect()
    try:
        return bool(conn.execute(
            "SELECT 1 FROM candidate_observations c JOIN agent_runs r ON r.run_id=c.run_id "
            "WHERE c.study_id=? AND c.data_profile='peptide_observation' "
            "AND COALESCE(c.record_status,'active')='active' "
            "AND c.extraction_status='completed' AND r.status='completed' "
            "AND lower(coalesce(r.model,'')) NOT IN ('test-model','test','mock','fixture','fake') LIMIT 1",
            (study_id,),
        ).fetchone())
    finally:
        conn.close()


def _already_processed(candidate_id: str) -> bool:
    """A paper is done when the queue state or the attempt ledger says so.

    ``failed`` / ``paused`` stay retryable; ``completed`` and ``no_observation``
    are terminal.  The legacy observation check covers records predating the
    ledger, so historical papers are not silently re-extracted either.
    """
    conn = agent_backend.connect()
    try:
        row = conn.execute(
            "SELECT extraction_status FROM literature_candidates WHERE candidate_id=?",
            (candidate_id,),
        ).fetchone()
        state = str((row["extraction_status"] if row else "") or "pending").strip().lower()
        if state in agent_backend.EXTRACTION_ATTEMPT_TERMINAL_STATUSES:
            return True
        # Only the LATEST attempt decides: a failed --force rerun must stay
        # retryable even if an older completed attempt still exists.
        attempt = conn.execute(
            "SELECT status FROM literature_extraction_attempts WHERE candidate_id=? "
            "ORDER BY rowid DESC LIMIT 1", (candidate_id,),
        ).fetchone()
        if attempt and str(attempt["status"] or "").strip().lower() in agent_backend.EXTRACTION_ATTEMPT_TERMINAL_STATUSES:
            return True
        # An explicit failed/paused state is authoritative.  Otherwise the
        # legacy observation check below would "resurrect" a failed rerun
        # simply because its archived rows were restored for rollback.
        if state in {"failed", "paused"}:
            return False
    finally:
        conn.close()
    return _already_completed(candidate_id)


def main() -> int:
    _configure_console_encoding()
    _load_saved_api_key()
    parser = argparse.ArgumentParser(description="Run resumable Agent peptide extraction on candidate IDs.")
    parser.add_argument("candidate_ids", nargs="*", help="literature candidate IDs; overrides TCR_PMHC_PAPER_IDS")
    parser.add_argument("--model", default="", help="model alias; defaults to TCR_PMHC_AGENT_MODEL or gpt-6-luna")
    parser.add_argument("--context", default="", help="evidence context character budget")
    parser.add_argument("--provider", default="", help="provider; defaults to CCSWITCH_PROVIDER or codebestie")
    parser.add_argument("--base-url", default="", help="OpenAI-compatible root; defaults to CCSWITCH_BASE_URL or CodeBestie")
    parser.add_argument("--protocol", default="", choices=("auto", "responses", "chat_completions"), help="request protocol")
    parser.add_argument("--reasoning-effort", default="", help="reasoning effort, or none")
    parser.add_argument(
        "--resume-run-id", default="",
        help="resume a saved Agent run/checkpoint for the first paper",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="replace the paper's effective result with a fresh extraction; older rows are archived, never deleted",
    )
    args = parser.parse_args()
    raw_ids = ",".join(args.candidate_ids).strip() or os.getenv("TCR_PMHC_PAPER_IDS", "").strip()
    ids = [item.strip() for item in raw_ids.split(",") if item.strip()]
    if not ids:
        raise SystemExit("TCR_PMHC_PAPER_IDS is empty")
    if os.getenv("TCR_PMHC_KEY_LOAD_FAILED") == "saved_key_unprotect_failed" and not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("保存的接口密钥无法由当前 Windows 用户解密；请在最新工作台中重新填写并点击“应用密钥”。")
    model = (
        args.model.strip()
        or os.getenv("CCSWITCH_MODEL", "")
        or os.getenv("TCR_PMHC_AGENT_MODEL", "gpt-6-luna")
    )
    provider = args.provider.strip() or os.getenv("CCSWITCH_PROVIDER", os.getenv("OPENAI_PROVIDER", "codebestie"))
    base_url = args.base_url.strip() or os.getenv("CCSWITCH_BASE_URL", os.getenv("OPENAI_BASE_URL", "https://codebestie.org"))
    protocol = args.protocol.strip() or os.getenv("CCSWITCH_PROTOCOL", os.getenv("OPENAI_PROTOCOL", "chat_completions"))
    reasoning_effort = args.reasoning_effort.strip() or os.getenv("CCSWITCH_REASONING_EFFORT", os.getenv("OPENAI_REASONING_EFFORT", "none"))
    chunk_chars = args.context.strip() or os.getenv("TCR_PMHC_AGENT_CHUNK_CHARS", "3500")
    os.environ["TCR_PMHC_AGENT_CHUNK_CHARS"] = chunk_chars
    os.environ.setdefault("TCR_PMHC_ENABLE_MODEL_EXTRACTION", "1")
    resume_run_id = args.resume_run_id.strip() or os.getenv("TCR_PMHC_RESUME_RUN_ID", "").strip()
    rows_by_id = {str(row["candidate_id"]): row for row in _candidate_rows(ids)}
    summaries: list[dict] = []
    for index, candidate_id in enumerate(ids, start=1):
        metadata = rows_by_id.get(candidate_id)
        if not metadata:
            summary = {"candidate_id": candidate_id, "status": "missing_metadata"}
            summaries.append(summary)
            print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
            continue
        path = _resolve_cached_path(metadata)
        if path is None:
            summary = {"candidate_id": candidate_id, "status": "missing_file", "path": str(metadata.get("downloaded_path") or "")}
            summaries.append(summary)
            print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
            continue
        if not args.force and _already_processed(candidate_id):
            summary = {"candidate_id": candidate_id, "status": "already_completed"}
            summaries.append(summary)
            print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
            continue
        study_id = _ensure_study(metadata)
        if args.force:
            # A human-published row is final.  Re-extracting would leave two
            # effective runs for one paper, so require explicit migration.
            conn = agent_backend.connect()
            try:
                published = conn.execute(
                    "SELECT COUNT(*) FROM candidate_observations "
                    "WHERE study_id=? AND COALESCE(record_status,'active')='active' "
                    "AND review_status='published'", (study_id,),
                ).fetchone()[0]
            finally:
                conn.close()
            if published:
                summary = {
                    "candidate_id": candidate_id, "study_id": study_id,
                    "status": "published_protected", "published_rows": int(published),
                }
                summaries.append(summary)
                print(
                    f"跳过强制重抽：该文献已有 {published} 条人工发布观察，需先做人工迁移。",
                    flush=True,
                )
                print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
                continue
        archived_ids: list[str] = []
        if args.force:
            archive = agent_backend.supersede_study_observations(study_id)
            archived_ids = list(archive.get("archived_candidate_ids") or [])
            if archived_ids or archive.get("protected_published"):
                print(
                    f"替换重抽：已归档旧版观察 {len(archived_ids)} 条（不删除）；"
                    f"保留人工已发布行 {len(archive.get('protected_published') or [])} 条。",
                    flush=True,
                )
        print(
            f"\n[{index}/{len(ids)}] {metadata.get('title') or candidate_id} "
            f"· provider={provider} · model={model} · protocol={protocol} · context={chunk_chars} · file={path.name}", flush=True,
        )
        started = time.monotonic()
        try:
            result = agent_backend.extract_candidate_fields_from_document(
                str(path),
                study_id=study_id,
                mode="candidate",
                provider_name=provider,
                model=model,
                base_url=base_url,
                protocol=protocol,
                reasoning_effort=reasoning_effort,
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
        result_status = str(summary.get("status") or "failed").strip().lower()
        obs_count = int(summary.get("candidate_observations") or 0)
        if result_status in {"failed", "paused", "cancelled"}:
            attempt_status = "failed"
        elif obs_count > 0:
            attempt_status = "completed"
        else:
            attempt_status = "no_observation"
        agent_backend.record_extraction_attempt(
            candidate_id=candidate_id, study_id=study_id,
            run_id=str(summary.get("run_id") or ""), status=attempt_status,
            observation_count=obs_count, model=model,
        )
        agent_backend.mark_candidate_extraction_status(candidate_id, attempt_status)
        summary["attempt_status"] = attempt_status
        if attempt_status != "completed" and archived_ids:
            restored = agent_backend.restore_archived_observations(archived_ids, study_id=study_id)
            summary["restored_archived"] = restored
            print(f"重跑未产出有效结果，已恢复 {restored} 条旧版观察。", flush=True)
        summaries.append(summary)
        print("PAPER_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
        if summary.get("status") in {"failed", "paused", "cancelled"}:
            print("停止后续论文；当前论文的证据和检查点已保留。", flush=True)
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
