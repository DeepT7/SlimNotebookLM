"""HTTP routes for structured brief document writing and DOCX/Markdown export."""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app import app_state
from app.capabilities import document_writer
from app.capabilities.sources import list_sources
from app.tools.builtin.image_tools import view_image

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/documents", tags=["documents"])


class CustomFieldItem(BaseModel):
    key: str = ""
    value: str = ""


class DocumentMetadata(BaseModel):
    doc_type: str = "custom"
    title: str = ""
    author: str = ""
    date: str = ""
    language: str = "Auto"
    audience: str = ""
    tone: str = ""
    length: str = ""
    sections: str = ""


class AutofillRequest(BaseModel):
    paths: Optional[list[str]] = None
    doc_type: str = "custom"
    model: Optional[str] = None


class GenerateDocumentRequest(BaseModel):
    paths: Optional[list[str]] = None
    metadata: DocumentMetadata = Field(default_factory=DocumentMetadata)
    custom_fields: list[CustomFieldItem] = Field(default_factory=list)
    instructions: str = ""
    model: Optional[str] = None


class ExportDocumentRequest(BaseModel):
    format: str = "docx"
    markdown: str = ""
    metadata: DocumentMetadata = Field(default_factory=DocumentMetadata)
    custom_fields: list[CustomFieldItem] = Field(default_factory=list)


def _resolve_paths(scope: str, paths: Optional[list[str]]) -> list[str]:
    if not scope:
        return []
    if paths is not None:
        return [p for p in paths if p]
    return [item["path"] for item in list_sources(scope) if item.get("path")]


@router.get("/presets")
def get_presets() -> dict:
    return {"presets": document_writer.list_presets()}


@router.get("/images")
def get_images(paths: Optional[str] = None) -> dict:
    scope = app_state.get_scope() or ""
    if not scope:
        return {"images": []}
    selected = [p.strip() for p in paths.split(",") if p.strip()] if paths is not None else None
    return {"images": document_writer.list_available_images(scope, selected)}


@router.get("/image/{image_id}")
def get_image_file(image_id: str) -> FileResponse:
    record = view_image(image_id=image_id)
    abs_path = str((record or {}).get("abs_path") or "").strip()
    if not abs_path:
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(abs_path)


@router.post("/autofill")
def autofill_brief(req: AutofillRequest) -> dict:
    try:
        scope = app_state.get_scope() or ""
        paths = _resolve_paths(scope, req.paths)
        if not scope or not paths:
            raise HTTPException(status_code=400, detail="Select at least one indexed source document first.")
        result = document_writer.autofill_brief(scope, paths, req.doc_type, model=req.model)
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        return result
    except HTTPException:
        raise
    except RuntimeError as exc:
        logger.warning("documents route failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        logger.exception("documents route error")
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


@router.post("/generate")
def generate_document(req: GenerateDocumentRequest) -> dict:
    try:
        scope = app_state.get_scope() or ""
        paths = _resolve_paths(scope, req.paths)
        result = document_writer.generate_document(
            scope=scope,
            paths=paths,
            metadata=req.metadata.model_dump(),
            custom_fields=[item.model_dump() for item in req.custom_fields],
            instructions=req.instructions,
            model=req.model,
        )
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        return result
    except HTTPException:
        raise
    except RuntimeError as exc:
        logger.warning("documents route failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        logger.exception("documents route error")
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


@router.post("/export")
def export_document(req: ExportDocumentRequest) -> Response:
    try:
        fmt = (req.format or "docx").strip().lower().lstrip(".")
        if fmt not in ("docx", "md"):
            raise HTTPException(status_code=400, detail="format must be 'docx' or 'md'")

        meta = req.metadata.model_dump()
        fields = [item.model_dump() for item in req.custom_fields]
        if fmt == "md":
            payload = document_writer.render_markdown_export(req.markdown, meta, fields)
            media_type = "text/markdown; charset=utf-8"
        else:
            payload = document_writer.render_docx_bytes(req.markdown, meta, fields)
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

        filename = document_writer.safe_filename(meta.get("title", ""), fmt)
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except HTTPException:
        raise
    except RuntimeError as exc:
        logger.warning("documents route failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        logger.exception("documents route error")
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")
