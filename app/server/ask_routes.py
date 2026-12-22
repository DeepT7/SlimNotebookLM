"""Multi-turn RAG question answering routes (standard and SSE streaming)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app import app_state
from app.capabilities.ask import (
    answer_without_context as cap_answer_without_context,
    ask as cap_ask,
)
from app.capabilities.router import (
    VALID_SCOPE_MODES,
    resolve_scope as cap_resolve_scope,
    route as cap_route,
)
from app.capabilities.sources import list_sources as cap_sources
from app.core.config import PRIMARY_DOCS_MAX
from app.reasoning.streaming import stream_events
from app.server.common import resolve_scope

router = APIRouter(tags=["ask"])


class AskRequest(BaseModel):
    query: str
    scope: Optional[str] = None
    conversation_id: Optional[str] = None
    path: Optional[str] = None  # restrict the answer to one document
    paths: Optional[list[str]] = None  # restrict to several documents (cross-paper)
    # Open notes supplied by the UI. Used only in No-Context / Notes Only mode
    # (every source switched off); ignored when documents are being searched.
    notes: Optional[list[str]] = None
    top_k: Optional[int] = None
    history: Optional[list[dict]] = None
    use_session: bool = True
    # Explicit switch: apply the sidebar source selection (server-side truth).
    # Distinguishes "no filter" from "the user unchecked everything".
    use_selection: bool = False
    allow_external: bool = False
    # Thinking mode: let the answer model reason before answering.
    thinking: bool = False
    model: Optional[str] = None
    save: bool = True


@dataclass
class TurnPlan:
    """Everything one /api/ask turn needs, decided in ``decide_turn``."""

    history: list[dict]        # messages used for this turn
    no_context: bool           # No-Context / Notes Only mode
    requested: list[str]       # explicit path(s) from the request
    routed_docs: list[str]     # documents the router picked (for mentions)
    last_used: list[str]       # exact scope of the previous turn
    source_files: list[str]    # every file in the folder (no-context branch)
    intent: str
    mode: str                  # scope_mode, normalized
    target: list[str] | None   # final scope; None = whole folder
    queries: list[str]         # per-document queries, aligned with target
    mentions: list[str]        # documents named this turn (working-set chips)


def decide_turn(request: AskRequest, scope: str, conv_id: str) -> TurnPlan:
    """Decide the whole turn (history, intent, scope, queries) in one function."""
    history = request.history
    if history is None and request.use_session:
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in app_state.get_session(conv_id)
            if isinstance(m, dict) and "role" in m and "content" in m
        ]
    else:
        history = history or []

    requested = list(dict.fromkeys(
        [*(request.paths or []), *([request.path] if request.path else [])]
    ))
    sources = cap_sources(scope) if (request.use_session or request.use_selection) else []
    source_paths = {s["path"] for s in sources if s.get("path")}
    last_used = [
        path for path in app_state.get_last_used_docs(conv_id) if path in source_paths
    ]

    selected: list[str] | None = None
    no_context = False
    if request.use_selection:
        excluded = set(app_state.get_excluded_docs())
        if excluded:
            selected = [
                s["path"] for s in sources
                if s.get("path") and s["path"] not in excluded
            ]
            no_context = not selected and not requested

    if no_context:
        return TurnPlan(
            history=history, no_context=True, requested=requested, routed_docs=[],
            last_used=last_used,
            source_files=[s.get("path") for s in sources if s.get("path")],
            intent="no_context", mode="", target=None, queries=[], mentions=[],
        )

    if request.use_session:
        routed = cap_route(scope, request.query, history, current_docs=last_used)
    else:
        routed = {"intent": "question", "scope_mode": "", "doc_paths": [], "queries": []}

    intent = routed.get("intent", "question")
    routed_docs = list(routed.get("doc_paths") or [])
    routed_queries = list(routed.get("queries") or [])
    mode = str(routed.get("scope_mode") or "").strip().upper()
    if mode not in VALID_SCOPE_MODES:
        mode = ""

    target, mode = _resolve_target(
        requested, selected, intent, mode, routed_docs, last_used
    )
    queries = _align_queries(target, routed_docs, routed_queries)

    inherited = (target or []) if (
        mode == "INHERIT_PREVIOUS"
        or (intent == "followup" and not routed_docs and target and target == last_used)
    ) else []
    mentions = requested or routed_docs or inherited

    return TurnPlan(
        history=history, no_context=False, requested=requested,
        routed_docs=routed_docs, last_used=last_used,
        source_files=[s.get("path") for s in sources if s.get("path")],
        intent=intent, mode=mode, target=target, queries=queries,
        mentions=mentions,
    )


def _resolve_target(
    requested: list[str],
    selected: list[str] | None,
    intent: str,
    mode: str,
    routed_docs: list[str],
    last_used: list[str],
) -> tuple[list[str] | None, str]:
    """Final document scope plus normalized mode."""
    if requested:
        return requested, "EXPLICIT_DOCS"
    if selected is not None:
        return selected, "EXPLICIT_DOCS"
    target = cap_resolve_scope(intent, mode, routed_docs, last_used)
    if mode == "INHERIT_PREVIOUS" and not target:
        return target, "GLOBAL_FOLDER"
    if not mode:
        if target and intent == "followup" and target == last_used:
            return target, "INHERIT_PREVIOUS"
        if target:
            return target, "EXPLICIT_DOCS"
        return target, "GLOBAL_FOLDER"
    return target, mode


def _align_queries(
    target: list[str] | None,
    routed_docs: list[str],
    routed_queries: list[str],
) -> list[str]:
    """Keep the router's per-document queries aligned with the final docs."""
    if (
        target
        and routed_docs
        and len(target) == len(routed_docs)
        and set(target) == set(routed_docs)
        and len(routed_queries) == len(routed_docs)
    ):
        query_by_doc = dict(zip(routed_docs, routed_queries))
        return [query_by_doc[path] for path in target]
    return routed_queries


def _execute_turn(
    request: AskRequest,
    plan: TurnPlan,
    scope: str,
    conv_id: str,
    emit: Callable | None = None,
) -> dict:
    """Update working set and invoke the appropriate answering capability."""
    working = app_state.get_active_docs(conv_id)
    if plan.mentions:
        app_state.set_active_docs([*working, *plan.mentions], conv_id)

    emit_kw = {"emit": emit} if emit is not None else {}
    if plan.no_context:
        return cap_answer_without_context(
            scope,
            request.query,
            chat_history=plan.history,
            notes=request.notes,
            files=plan.source_files,
            thinking=request.thinking,
            model=request.model,
            **emit_kw,
        )
    return cap_ask(
        scope,
        request.query,
        chat_history=plan.history,
        allow_external=request.allow_external,
        thinking=request.thinking,
        model=request.model,
        doc_paths=plan.target or None,
        top_k=request.top_k,
        intent=plan.intent,
        queries=plan.queries or None,
        **emit_kw,
    )


def _finish_turn(
    request: AskRequest, plan: TurnPlan, result: dict, conv_id: str
) -> dict:
    """Post-answer bookkeeping shared by ``/api/ask`` and ``/api/ask/stream``."""
    app_state.set_last_used_docs(plan.target or [], conv_id)

    if plan.intent != "chat":
        answered = list(dict.fromkeys(
            s.get("path") for s in result.get("sources", []) if s.get("path")
        ))[:PRIMARY_DOCS_MAX]
        if answered:
            app_state.set_primary_docs(answered, conv_id)
        elif plan.target:
            app_state.set_primary_docs(plan.target, conv_id)

    if request.save:
        app_state.append_turns(
            conv_id,
            [
                {"role": "user", "content": request.query},
                {
                    "role": "assistant",
                    "content": result.get("answer", ""),
                    "sources": result.get("sources") or [],
                    "external_sources": result.get("external_sources") or [],
                },
            ],
        )
    return {
        **result,
        "intent": result.get("intent", plan.intent),
        "scope_mode": plan.mode,
        "conversation_id": conv_id,
        "working_set": app_state.get_active_docs(conv_id),
        "primary_docs": app_state.get_primary_docs(conv_id),
        "routed_queries": plan.queries,
    }


@router.post("/api/ask")
def ask(request: AskRequest) -> dict:
    scope = resolve_scope(request.scope)
    if not scope:
        raise HTTPException(status_code=400, detail="no scope selected")
    conv_id = request.conversation_id or app_state.DEFAULT_CONVERSATION
    plan = decide_turn(request, scope, conv_id)
    result = _execute_turn(request, plan, scope, conv_id)
    return _finish_turn(request, plan, result, conv_id)


@router.post("/api/ask/stream")
def ask_stream(request: AskRequest) -> StreamingResponse:
    """Same turn as ``/api/ask``, streamed as Server-Sent Events."""
    scope = resolve_scope(request.scope)
    if not scope:
        raise HTTPException(status_code=400, detail="no scope selected")
    conv_id = request.conversation_id or app_state.DEFAULT_CONVERSATION

    def body(emit) -> None:
        try:
            plan = decide_turn(request, scope, conv_id)
        except Exception as error:  # noqa: BLE001 - surface as an SSE error
            print(f"ask_stream: routing failed ({error})")
            emit("error", {"message": str(error) or "routing failed"})
            return

        result = _execute_turn(request, plan, scope, conv_id, emit=emit)
        emit("done", _finish_turn(request, plan, result, conv_id))

    return StreamingResponse(
        stream_events(body),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # Disable proxy buffering (nginx) so status lines arrive immediately.
            "X-Accel-Buffering": "no",
        },
    )
