"""Workspace boundary and safe file operations for the general Agent."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(os.getenv("TCR_PMHC_DATA_ROOT", str(APP_ROOT))).resolve()
WORKSPACE_ROOT = Path(os.getenv("TCR_PMHC_WORKSPACE", str(DATA_ROOT / "workspace"))).resolve()
MAX_READ_BYTES = 2 * 1024 * 1024


SNAPSHOT_DIR = ".snapshots"
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024


def ensure_workspace() -> Path:
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    (WORKSPACE_ROOT / ".trash").mkdir(parents=True, exist_ok=True)
    (WORKSPACE_ROOT / ".artifacts").mkdir(parents=True, exist_ok=True)
    (WORKSPACE_ROOT / SNAPSHOT_DIR).mkdir(parents=True, exist_ok=True)
    return WORKSPACE_ROOT


def _safe_component(value: str, default: str = "shared") -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._-")
    return text[:120] or default


def session_workspace(conversation_id: str = "") -> Path:
    root = ensure_workspace()
    path = root / "sessions" / _safe_component(conversation_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_path(path: str | Path, *, base: str | Path | None = None, must_exist: bool = False) -> Path:
    """Resolve a path and refuse anything outside the workspace boundary."""
    root = ensure_workspace()
    raw = Path(str(path or "")).expanduser()
    if not raw.is_absolute():
        start = Path(base) if base is not None else root / "sessions" / "shared"
        raw = safe_path(str(start), base=root).resolve() / raw
    resolved = raw.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"路径超出工作区边界：{resolved}") from exc
    if must_exist and not resolved.exists():
        raise FileNotFoundError(str(resolved))
    return resolved


def relative_path(path: str | Path) -> str:
    resolved = safe_path(path)
    try:
        return resolved.relative_to(ensure_workspace()).as_posix()
    except ValueError:
        return resolved.as_posix()


def list_directory(path: str = "", recursive: bool = False, limit: int = 300) -> dict[str, Any]:
    target = safe_path(path or "")
    if not target.exists():
        return {"root": relative_path(target), "entries": [], "note": "目录不存在"}
    if target.is_file():
        target = target.parent
    entries = []
    iterator = target.rglob("*") if recursive else target.iterdir()
    for item in iterator:
        if ".trash" in item.parts or SNAPSHOT_DIR in item.parts:
            continue
        try:
            stat = item.stat()
            entries.append({
                "path": relative_path(item),
                "name": item.name,
                "type": "directory" if item.is_dir() else "file",
                "size": int(stat.st_size) if item.is_file() else 0,
                "modified_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
            })
        except OSError:
            continue
        if len(entries) >= max(1, min(int(limit or 300), 2000)):
            break
    return {"root": relative_path(target), "entries": entries, "count": len(entries)}


def read_file(path: str, max_bytes: int = MAX_READ_BYTES) -> dict[str, Any]:
    target = safe_path(path, must_exist=True)
    if target.is_dir():
        raise IsADirectoryError(str(target))
    size = target.stat().st_size
    if size > max(1, int(max_bytes or MAX_READ_BYTES)):
        content = target.read_bytes()[: max(1, int(max_bytes or MAX_READ_BYTES))].decode("utf-8", "replace")
        truncated = True
    else:
        content = target.read_text(encoding="utf-8", errors="replace")
        truncated = False
    return {
        "path": relative_path(target),
        "content": content,
        "size": size,
        "truncated": truncated,
        "suffix": target.suffix.lower(),
    }


def _snapshot_index_path() -> Path:
    return ensure_workspace() / SNAPSHOT_DIR / "index.jsonl"


def snapshot_file(path: str | Path, reason: str = "write", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Copy the current file state before a mutation so it can be undone."""
    root = ensure_workspace()
    target = safe_path(path)
    snapshot_id = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time_ns() % 100000)}"
    existed = target.exists() and target.is_file()
    entry: dict[str, Any] = {
        "action": "snapshot",
        "snapshot_id": snapshot_id,
        "path": relative_path(target),
        "existed": existed,
        "reason": str(reason or "write"),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "extra": dict(extra or {}),
    }
    if existed:
        if target.stat().st_size > MAX_SNAPSHOT_BYTES:
            entry["skipped"] = "文件超过快照大小上限，未备份"
        else:
            blob = root / SNAPSHOT_DIR / snapshot_id / relative_path(target)
            blob.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, blob)
            entry["blob"] = blob.relative_to(root).as_posix()
    with _snapshot_index_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    return entry


def _snapshot_records() -> list[dict[str, Any]]:
    path = _snapshot_index_path()
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except Exception:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _path_from_relative(value: str | Path) -> Path:
    """Resolve a workspace-relative path without re-prefixing sessions/shared."""
    root = ensure_workspace()
    target = (root / str(value or "")).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"路径超出工作区边界：{target}") from exc
    return target


def _normalise_relative(value: str | Path) -> str:
    """Collapse repeated sessions/shared prefixes used by relative callers."""
    text = str(value or "").replace("\\", "/").strip("/")
    prefix = "sessions/shared/"
    while text.startswith(prefix):
        text = text[len(prefix):]
    return text


def list_snapshots(limit: int = 50) -> dict[str, Any]:
    """List recent pre-change snapshots and whether they were undone."""
    rows = _snapshot_records()
    undone = {
        str(item.get("snapshot_id") or "")
        for item in rows if str(item.get("action") or "") == "undo"
    }
    snapshots = []
    for item in reversed([row for row in rows if str(row.get("action") or "") == "snapshot"]):
        snapshots.append({
            "snapshot_id": item.get("snapshot_id"),
            "path": item.get("path"),
            "reason": item.get("reason"),
            "created_at": item.get("created_at"),
            "existed": bool(item.get("existed")),
            "undone": str(item.get("snapshot_id") or "") in undone,
            "skipped": item.get("skipped", ""),
        })
        if len(snapshots) >= max(1, min(int(limit or 50), 500)):
            break
    return {"snapshots": snapshots, "count": len(snapshots)}


def undo_last_change(path: str = "") -> dict[str, Any]:
    """Restore the newest snapshot, optionally for one file only."""
    root = ensure_workspace()
    rows = _snapshot_records()
    undone = {
        str(item.get("snapshot_id") or "")
        for item in rows if str(item.get("action") or "") == "undo"
    }
    wanted = _normalise_relative(relative_path(path)) if str(path or "").strip() else ""
    candidates = [
        item for item in rows
        if str(item.get("action") or "") == "snapshot"
        and str(item.get("snapshot_id") or "") not in undone
    ]
    if wanted:
        candidates = [
            item for item in candidates
            if _normalise_relative(item.get("path")) == wanted
        ]
    if not candidates:
        raise ValueError("没有可撤销的修改" + (f"：{wanted}" if wanted else ""))
    record = candidates[-1]
    target = _path_from_relative(str(record.get("path") or ""))
    if record.get("existed"):
        blob_rel = str(record.get("blob") or "")
        if not blob_rel:
            raise ValueError(f"该快照没有可恢复内容：{record.get('path')}")
        blob = root / blob_rel
        if not blob.exists():
            raise FileNotFoundError(f"快照文件已丢失：{blob_rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(blob, target)
    elif target.exists():
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    entry = {
        "action": "undo",
        "snapshot_id": record.get("snapshot_id"),
        "path": record.get("path"),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with _snapshot_index_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    record_artifact(target, "file", {"action": "undo_last_change"})
    return {
        "path": record.get("path"),
        "restored_from": record.get("blob", ""),
        "existed": bool(record.get("existed")),
        "action": "restored" if record.get("existed") else "removed",
        "snapshot_id": record.get("snapshot_id"),
    }


def write_file(path: str, content: str) -> dict[str, Any]:
    target = safe_path(path)
    snapshot_file(target, "write_file")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(content or ""), encoding="utf-8")
    record_artifact(target, "file", {"action": "write_file"})
    return {"path": relative_path(target), "size": target.stat().st_size, "action": "written"}


def apply_patch(path: str, search: str, replace: str, occurrence: int = 0) -> dict[str, Any]:
    target = safe_path(path, must_exist=True)
    snapshot_file(target, "apply_patch")
    text = target.read_text(encoding="utf-8", errors="replace")
    needle = str(search or "")
    if not needle:
        raise ValueError("apply_patch 需要提供非空 search")
    count = text.count(needle)
    if count <= 0:
        raise ValueError("没有找到需要替换的内容")
    index = int(occurrence or 0)
    if index < 0 or index >= count:
        raise ValueError(f"occurrence 超出范围：0..{count - 1}")
    parts = text.split(needle)
    rebuilt = needle.join(parts[: index + 1]) + str(replace or "") + needle.join(parts[index + 1 :])
    target.write_text(rebuilt, encoding="utf-8")
    record_artifact(target, "file", {"action": "apply_patch"})
    return {"path": relative_path(target), "matches": count, "replaced_occurrence": index}


def search_files(query: str, path: str = "", limit: int = 100) -> dict[str, Any]:
    term = str(query or "").strip().lower()
    if not term:
        raise ValueError("search_files 需要提供查询词")
    base = safe_path(path or "")
    hits = []
    for item in base.rglob("*") if base.is_dir() else [base]:
        if ".trash" in item.parts or SNAPSHOT_DIR in item.parts or not item.is_file():
            continue
        name_hit = term in item.name.lower()
        content_hit = False
        if not name_hit and item.stat().st_size <= MAX_READ_BYTES:
            try:
                content_hit = term in item.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                content_hit = False
        if name_hit or content_hit:
            hits.append({
                "path": relative_path(item),
                "name_match": name_hit,
                "content_match": content_hit,
            })
        if len(hits) >= max(1, min(int(limit or 100), 500)):
            break
    return {"query": term, "hits": hits, "count": len(hits)}


def move_file(source: str, destination: str) -> dict[str, Any]:
    src = safe_path(source, must_exist=True)
    dst = safe_path(destination)
    snapshot_file(src, "move_file", {"destination": relative_path(dst)})
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    record_artifact(dst, "file", {"action": "move_file", "source": relative_path(src)})
    return {"source": relative_path(src), "destination": relative_path(dst)}


def delete_file(path: str) -> dict[str, Any]:
    """Move a file into the workspace trash instead of permanently deleting it."""
    source = safe_path(path, must_exist=True)
    trash = ensure_workspace() / ".trash"
    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time_ns() % 100000)}"
    target = trash / f"{stamp}_{source.name}"
    counter = 1
    while target.exists():
        target = trash / f"{stamp}_{counter}_{source.name}"
        counter += 1
    shutil.move(str(source), str(target))
    return {"path": relative_path(source), "trash_path": relative_path(target), "action": "moved_to_trash"}


def record_artifact(path: str | Path, kind: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    root = ensure_workspace()
    target = safe_path(path)
    entry = {
        "path": relative_path(target),
        "kind": str(kind or "file"),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "metadata": dict(metadata or {}),
    }
    log_path = root / ".artifacts" / "artifacts.jsonl"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    return entry


def list_artifacts(limit: int = 100) -> dict[str, Any]:
    log_path = ensure_workspace() / ".artifacts" / "artifacts.jsonl"
    if not log_path.exists():
        return {"artifacts": []}
    rows = []
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    rows.reverse()
    return {"artifacts": rows[: max(1, min(int(limit or 100), 1000))]}
