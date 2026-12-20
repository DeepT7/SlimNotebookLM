"""HTTP routes for structured slide deck generation and 16:9 PPTX export."""

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import app_state
from app.capabilities import slide_generator
from app.capabilities.document_writer import safe_filename
from app.server.documents_routes import _resolve_paths, _run_route

router = APIRouter(prefix="/api/slides", tags=["slides"])


class GenerateSlidesRequest(BaseModel):
    paths: Optional[list[str]] = None
    instructions: str = ""
    language: str = "English"
    theme: str = "clean_light"
    slide_count: Optional[int] = None
    audience: str = ""
    include_notes: bool = True
    model: Optional[str] = None


class ExportSlidesRequest(BaseModel):
    deck: dict[str, Any] = Field(default_factory=dict)
    theme: str = "clean_light"


@router.get("/themes")
def get_themes() -> dict:
    return {"themes": slide_generator.list_themes()}


@router.post("/generate")
def generate_slides(req: GenerateSlidesRequest) -> dict:
    def _exec() -> dict:
        scope = app_state.get_scope() or ""
        result = slide_generator.generate_slides(
            scope=scope,
            paths=_resolve_paths(scope, req.paths),
            instructions=req.instructions,
            language=req.language,
            theme=req.theme,
            slide_count=req.slide_count,
            audience=req.audience,
            include_notes=req.include_notes,
            model=req.model,
        )
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        return result

    return _run_route(_exec, label="slides")


@router.post("/export")
def export_slides(req: ExportSlidesRequest) -> Response:
    def _exec() -> Response:
        if not req.deck:
            raise HTTPException(status_code=400, detail="Slide deck data is required.")
        payload = slide_generator.render_pptx_bytes(req.deck, req.theme)
        filename = safe_filename(str(req.deck.get("title") or "slides"), "pptx")
        return Response(
            content=payload,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return _run_route(_exec, label="slides")
