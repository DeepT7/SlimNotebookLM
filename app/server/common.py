"""Shared helpers used across FastAPI server route modules."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import HTTPException

from app import app_state, jobs
from app.capabilities.registry import build_missing as cap_build_cards
from app.indexing.manager import get_manager
from app.ingestion.folder import sync_folder


def resolve_scope(scope: Optional[str]) -> str | None:
    """Return the explicit scope or fall back to the active workspace scope."""
    return scope or app_state.get_scope()


def require_scope(scope: Optional[str]) -> str:
    """Return the resolved scope or raise HTTP 400 when none is selected."""
    resolved = resolve_scope(scope)
    if not resolved:
        raise HTTPException(status_code=400, detail="no scope selected")
    return resolved


def queue_cards(scope: str) -> None:
    """Build missing/stale document cards in the background (deduplicated)."""
    name = f"cards:{scope}"
    for job in jobs.list_jobs():
        if job["name"] == name and job["status"] in ("queued", "running"):
            return
    jobs.submit(name, cap_build_cards, scope, force=False)


def sync_scope(scope: str, on_progress=None) -> dict:
    """Index changed files, keep real-time updates on, and refresh cards."""
    stats = (
        sync_folder(Path(scope), reset=False, on_progress=on_progress)
        if scope
        else {"error": "scope is required"}
    )
    get_manager().ensure_watcher(scope)
    queue_cards(scope)
    return stats
