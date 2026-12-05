"""Artifact registry facade for the general Agent."""

from __future__ import annotations

from typing import Any

from .workspace import list_artifacts, record_artifact, relative_path, safe_path

__all__ = ["record_artifact", "list_artifacts", "artifact_info"]


def artifact_info(path: str) -> dict[str, Any]:
    target = safe_path(path, must_exist=True)
    return {
        "path": relative_path(target),
        "size": target.stat().st_size,
        "suffix": target.suffix.lower(),
    }
