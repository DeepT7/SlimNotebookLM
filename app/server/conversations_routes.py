"""Conversation history, session, working set, and source selection routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import app_state

router = APIRouter(tags=["conversations"])


class WorkingSetRequest(BaseModel):
    paths: list[str] = []
    conversation_id: Optional[str] = None


class ConversationUpdateRequest(BaseModel):
    title: Optional[str] = None
    pinned: Optional[bool] = None


class SelectionRequest(BaseModel):
    paths: list[str] = []  # documents to EXCLUDE from the query scope


@router.get("/api/session")
def session(conversation_id: str = app_state.DEFAULT_CONVERSATION) -> list[dict]:
    return app_state.get_session(conversation_id)


@router.post("/api/conversation/new")
def conversation_new() -> dict:
    """Create an empty conversation and return its id."""
    return {"conversation_id": app_state.new_conversation()}


@router.get("/api/conversations")
def conversations() -> list[dict]:
    """Recent conversations (id, title, message count, last update)."""
    return app_state.list_conversations()


@router.patch("/api/conversation/{conversation_id}")
def conversation_update(conversation_id: str, request: ConversationUpdateRequest) -> dict:
    """Rename or pin/unpin one conversation."""
    updated = app_state.update_conversation(
        conversation_id,
        title=request.title,
        pinned=request.pinned,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return updated


@router.delete("/api/conversation/{conversation_id}")
def conversation_delete(conversation_id: str) -> dict:
    """Delete one conversation by id."""
    if not app_state.delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"deleted": True, "conversation_id": conversation_id}


@router.post("/api/working-set")
def set_working_set(request: WorkingSetRequest) -> dict:
    """Replace the working set (used by the header to unpin a document)."""
    conv_id = request.conversation_id or app_state.DEFAULT_CONVERSATION
    active = list(dict.fromkeys(p for p in request.paths if p))
    app_state.set_active_docs(active, conv_id)
    primary = [p for p in app_state.get_primary_docs(conv_id) if p in active]
    app_state.set_primary_docs(primary, conv_id)
    return {"conversation_id": conv_id, "active_docs": active, "primary_docs": primary}


@router.post("/api/selection")
def set_selection(request: SelectionRequest) -> dict:
    return {"excluded_docs": app_state.set_excluded_docs(request.paths)}
