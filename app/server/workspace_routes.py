"""Workspace, indexing, settings, models, and background job routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import app_state, jobs
from app.core import providers
from app.core.config import OPENROUTER_GENERATION_MODELS
from app.core.scope import validate_folder
from app.indexing.manager import get_manager
from app.server.common import resolve_scope, sync_scope
from app.server.folder_picker import pick_folder as pick_folder_path

_INITIAL_GENERATION_MODELS = OPENROUTER_GENERATION_MODELS

router = APIRouter(tags=["workspace"])


class ScopeRequest(BaseModel):
    path: str
    conversation_id: Optional[str] = None


class SyncRequest(BaseModel):
    scope: Optional[str] = None


class PrefsRequest(BaseModel):
    # Days without use after which a folder is auto-cleaned; 0 disables it.
    auto_clean_days: Optional[int] = None


@router.get("/api/health")
def health() -> dict:
    return {"ok": True}


@router.get("/api/models")
def models() -> dict:
    """Configured answering models (in default fallback order)."""
    if OPENROUTER_GENERATION_MODELS is not _INITIAL_GENERATION_MODELS:
        items = list(OPENROUTER_GENERATION_MODELS)
    else:
        items = providers.get_role_models("generation") or list(OPENROUTER_GENERATION_MODELS)
    return {"models": items, "default": items[0] if items else None}


@router.post("/api/pick-folder")
def pick_folder() -> dict:
    """Open the OS-native folder dialog on the machine running the server."""
    try:
        return {"path": pick_folder_path()}
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error))


@router.get("/api/state")
def state(conversation_id: str = app_state.DEFAULT_CONVERSATION) -> dict:
    return app_state.snapshot(conversation_id)


@router.post("/api/scope")
def set_scope(request: ScopeRequest) -> dict:
    # Check that the typed path is a real directory before saving it.
    try:
        path = validate_folder(request.path)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    conv_id = request.conversation_id or app_state.DEFAULT_CONVERSATION
    app_state.set_scope(path.as_posix(), conv_id)
    # Start watching the new folder (previous watcher is stopped).
    try:
        get_manager().start(path.as_posix())
    except Exception as error:
        print(f"warning: could not start file watcher: {error}")
    return app_state.snapshot(conv_id)


@router.post("/api/sync")
def sync(request: SyncRequest) -> dict:
    """Queue an incremental re-index; poll ``/api/job/{id}`` for the result."""
    scope = resolve_scope(request.scope)
    if not scope:
        raise HTTPException(status_code=400, detail="no scope selected")

    name = f"sync:{scope}"
    for job in jobs.list_jobs():
        if job["name"] == name and job["status"] in ("queued", "running"):
            return {"job_id": job["id"], "deduplicated": True}

    return {"job_id": jobs.submit_with_progress(name, sync_scope, scope)}


@router.get("/api/index/failures")
def index_failures(scope: Optional[str] = None) -> list[dict]:
    """Files whose last indexing attempt failed, with the reason (for the UI)."""
    from app.indexing.metadata import get_cache

    target = resolve_scope(scope)
    if not target:
        return []
    return get_cache().failed(target)


@router.post("/api/prune")
def prune(scope: Optional[str] = None, orphans: bool = False) -> dict:
    """Manually drop one folder's index, or clean orphaned registry/insights."""
    from app.indexing.maintenance import prune_orphans, prune_scope

    if orphans:
        return prune_orphans()
    target = resolve_scope(scope)
    if not target:
        raise HTTPException(status_code=400, detail="no scope selected")
    return {"scope": target, **prune_scope(target)}


@router.get("/api/settings")
def get_settings() -> dict:
    """Cleanup preferences plus the folders currently held in the index."""
    from app.indexing.maintenance import _effective_ttl_days, _scope_last_used
    from app.indexing.metadata import get_cache

    cache = get_cache()
    folders = []
    for scope in cache.scopes():
        folder_state = cache.scope_state(scope) or {}
        folders.append(
            {
                "scope": scope,
                "files": len(cache.rows(scope)),
                "last_used": _scope_last_used(folder_state, list(cache.rows(scope).values())),
            }
        )
    folders.sort(key=lambda f: f["last_used"], reverse=True)
    return {
        "auto_clean_days": app_state.get_settings().get("auto_clean_days", 0),
        "ttl_days": int(_effective_ttl_days()),
        "folders": folders,
    }


@router.post("/api/settings")
def update_settings(request: PrefsRequest) -> dict:
    values = {}
    if request.auto_clean_days is not None:
        if request.auto_clean_days < 0:
            raise HTTPException(status_code=400, detail="days must be >= 0")
        values["auto_clean_days"] = int(request.auto_clean_days)
    app_state.set_settings(values)
    return get_settings()


@router.get("/api/job/{job_id}")
def job_status(job_id: str) -> dict:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job id")
    return job
