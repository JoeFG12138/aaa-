"""Markdown skill loader with lightweight front matter support."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SKILL_ROOT = APP_ROOT / "skills"


def parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    lines = str(text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, str(text or "")
    for index in range(1, len(lines)):
        if lines[index].strip() != "---":
            continue
        meta: dict[str, Any] = {}
        for line in lines[1:index]:
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key = key.strip().lower()
            value = value.strip()
            if not key:
                continue
            if value.startswith("[") and value.endswith("]"):
                meta[key] = [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]
            else:
                meta[key] = value.strip("'\"")
        return meta, "\n".join(lines[index + 1 :]).strip()
    return {}, str(text or "")


def choose_skill(instruction: str, task_type: str = "") -> str:
    """Route an instruction to a bundled skill without invoking the model."""
    text = f"{task_type}\n{instruction}".lower()
    if any(word in text for word in ("脚本", "代码", "python", "run_tests", "pytest", "执行命令")):
        return "coding_task"
    if any(word in text for word in ("excel", "csv", "表格", "统计", "数据分析", "图表")):
        return "data_analysis"
    if any(word in text for word in ("报告", "word", "docx", "文档生成", "总结成文档")):
        return "document_report"
    if any(word in text for word in ("网页", "website", "web search", "调研", "新闻", "检索资料")):
        return "general_research"
    if any(word in text for word in ("证据", "evidence", "错挂", "核验")):
        return "evidence_audit"
    if any(word in text for word in ("抽取", "提取", "论文", "extract_literature", "字段提案")):
        return "peptide_extraction"
    if any(word in text for word in ("肽", "抗原", "tcr", "pmhc", "mhc", "检索")):
        return "peptide_retrieval"
    return "tcr-pmhc-workflow"


def skill_catalog(root: str | Path | None = None) -> list[dict[str, Any]]:
    """Return the lightweight skill index used in the system prompt.

    The full instructions stay on disk and are loaded only when the model
    calls ``load_skill``.  This keeps a large skill library from consuming
    the whole context window before the task even starts.
    """
    return [
        {key: value for key, value in item.items() if key != "instructions"}
        for item in load_skills(root)
    ]


def get_skill(skill_id: str, root: str | Path | None = None) -> dict[str, Any]:
    """Load one skill with its full instructions."""
    key = str(skill_id or "").strip()
    if not key:
        raise KeyError("load_skill 需要提供 skill_id")
    for item in load_skills(root):
        if str(item.get("skill_id") or "") == key:
            return item
    available = ", ".join(str(item.get("skill_id") or "") for item in load_skills(root))
    raise KeyError(f"未找到 Skill：{key}；可用技能：{available}")


def load_skills(root: str | Path | None = None) -> list[dict[str, Any]]:
    base = Path(root or DEFAULT_SKILL_ROOT)
    if not base.exists():
        return []
    skills = []
    for path in sorted(base.glob("*/SKILL.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        meta, instructions = parse_front_matter(text)
        skill_id = path.parent.name.strip()
        title = str(meta.get("name") or "").strip()
        if not title:
            title = next((line.lstrip("# ").strip() for line in instructions.splitlines()
                          if line.startswith("# ")), skill_id)
        release = load_release(skill_id, base)
        skills.append({
            "skill_id": skill_id,
            "name": title,
            "description": str(meta.get("description") or f"本地工作流 Skill：{title}"),
            "kind": str(meta.get("kind") or "workflow"),
            "version": str(meta.get("version") or release.get("active") or "draft"),
            "status": str(meta.get("status") or release.get("status") or "draft"),
            "allowed_tools": meta.get("allowed_tools") or [],
            "path": str(path),
            "instructions": instructions[:24000],
        })
    return skills


def skill_directory(skill_id: str, root: str | Path | None = None) -> Path:
    key = re.sub(r"[^A-Za-z0-9_-]+", "_", str(skill_id or "").strip())
    if not key:
        raise ValueError("skill_id 不能为空")
    return Path(root or DEFAULT_SKILL_ROOT) / key


def release_file(skill_id: str, root: str | Path | None = None) -> Path:
    return skill_directory(skill_id, root) / "release.json"


def load_release(skill_id: str, root: str | Path | None = None) -> dict[str, Any]:
    path = release_file(skill_id, root)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_release(skill_id: str, value: dict[str, Any], root: str | Path | None = None) -> None:
    path = release_file(skill_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe_version(version: str) -> str:
    key = re.sub(r"[^A-Za-z0-9._-]+", "_", str(version or "").strip())
    if not key or key in {".", ".."}:
        raise ValueError("版本号无效")
    return key[:80]


def _with_front_matter(text: str, version: str) -> str:
    lines = str(text or "").splitlines()
    if lines and lines[0].strip() == "---" and "---" in lines[1:]:
        end = lines.index("---", 1)
        block = lines[1:end]
        block = [line for line in block if not re.match(r"^\s*(version|status)\s*:", line)]
        block.extend([f"version: {version}", "status: published"])
        return "\n".join(["---"] + block + ["---"] + lines[end + 1:]).strip() + "\n"
    return f"---\nversion: {version}\nstatus: published\n---\n{str(text or '').strip()}\n"


def list_skill_versions(skill_id: str, root: str | Path | None = None) -> list[dict[str, Any]]:
    directory = skill_directory(skill_id, root)
    current = directory / "SKILL.md"
    release = load_release(skill_id, root)
    versions: list[dict[str, Any]] = []
    if current.exists():
        meta, _ = parse_front_matter(current.read_text(encoding="utf-8"))
        versions.append({
            "version": str(meta.get("version") or release.get("active") or "draft"),
            "status": str(meta.get("status") or release.get("status") or "draft"),
            "source": "current",
            "path": str(current),
        })
    for path in sorted((directory / "versions").glob("*.md")) if (directory / "versions").exists() else []:
        meta, _ = parse_front_matter(path.read_text(encoding="utf-8"))
        versions.append({
            "version": str(meta.get("version") or path.stem),
            "status": "published",
            "source": "snapshot",
            "path": str(path),
        })
    history = release.get("history") if isinstance(release.get("history"), list) else []
    for item in history:
        if not isinstance(item, dict):
            continue
        for entry in versions:
            if entry["version"] == str(item.get("version") or ""):
                entry.update({
                    "note": str(item.get("note") or ""),
                    "actor": str(item.get("actor") or ""),
                    "published_at": str(item.get("published_at") or ""),
                })
    return versions


def publish_skill(skill_id: str, version: str, *, note: str = "",
                  actor: str = "gui_user", root: str | Path | None = None) -> dict[str, Any]:
    directory = skill_directory(skill_id, root)
    current = directory / "SKILL.md"
    if not current.exists():
        raise FileNotFoundError(f"技能不存在：{skill_id}")
    key = _safe_version(version)
    updated = _with_front_matter(current.read_text(encoding="utf-8"), key)
    versions_dir = directory / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    snapshot = versions_dir / f"{key}.md"
    snapshot.write_text(updated, encoding="utf-8")
    current.write_text(updated, encoding="utf-8")
    release = load_release(skill_id, root)
    history = release.get("history") if isinstance(release.get("history"), list) else []
    history = [item for item in history if not (isinstance(item, dict) and item.get("version") == key)]
    history.append({
        "version": key, "note": str(note or ""), "actor": str(actor or "gui_user"),
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    })
    _write_release(skill_id, {
        "skill_id": skill_id, "status": "published", "active": key, "history": history,
    }, root)
    return {"skill_id": skill_id, "version": key, "path": str(snapshot), "history": history}


def activate_skill_version(skill_id: str, version: str,
                           root: str | Path | None = None) -> dict[str, Any]:
    directory = skill_directory(skill_id, root)
    snapshot = directory / "versions" / f"{_safe_version(version)}.md"
    if not snapshot.exists():
        raise FileNotFoundError(f"未找到技能版本：{skill_id}@{version}")
    (directory / "SKILL.md").write_text(snapshot.read_text(encoding="utf-8"), encoding="utf-8")
    release = load_release(skill_id, root)
    release["skill_id"] = skill_id
    release["status"] = "published"
    release["active"] = _safe_version(version)
    _write_release(skill_id, release, root)
    return {"skill_id": skill_id, "active": release["active"]}
