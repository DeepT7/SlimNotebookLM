"""Capability: keep a scope's index fresh (incremental)."""

from pathlib import Path
from typing import Callable

from app.ingestion.folder import sync_folder


def sync(scope: str, on_progress: Callable[..., None] | None = None) -> dict:
    """Re-index ``scope``. Only changed files are re-chunked/re-embedded."""
    if not scope:
        return {"error": "scope is required"}
    return sync_folder(Path(scope), reset=False, on_progress=on_progress)