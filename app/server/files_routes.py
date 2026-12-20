"""Raw file streaming, Office-to-PDF conversion, viewer preview, and sources routes."""

from __future__ import annotations

import mimetypes
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.capabilities.sources import file_chunks as cap_file_chunks, list_sources as cap_sources
from app.core.scope import normalize_root
from app.indexing.content import ContentError, resolve_safe_path
from app.indexing.manager import get_manager
from app.server.common import resolve_scope
from app.server.office_pdf import (
    OfficeConversionError,
    can_convert_office,
    convert_to_pdf,
    is_office_file,
)

router = APIRouter(tags=["files"])


def _chunks_to_markdown(chunks: list[dict]) -> str:
    """Stitch indexed chunks into readable Markdown with section headings."""
    parts: list[str] = []
    last_heading = ""
    for chunk in chunks:
        text = (chunk.get("text") or "").strip()
        if not text:
            continue
        heading = (
            chunk.get("section_title_clean")
            or chunk.get("section_heading")
            or ""
        ).strip()
        if heading and heading != last_heading:
            if not text.startswith("#"):
                parts.append(f"## {heading}")
            last_heading = heading
        parts.append(text)
    return "\n\n".join(parts)


@router.get("/api/file/raw")
def file_raw(
    path: str = "",
    scope: Optional[str] = None,
    as_pdf: bool = False,
) -> FileResponse:
    """Stream a file inline; when ``as_pdf=true``, convert Office files via LibreOffice."""
    scope = resolve_scope(scope)
    if not scope:
        raise HTTPException(status_code=400, detail="no scope selected")
    try:
        _root, target = resolve_safe_path(scope, path)
    except ContentError as error:
        code = 404 if "file not found" in str(error) else 400
        raise HTTPException(status_code=code, detail=str(error)) from error

    if as_pdf:
        if target.suffix.lower() == ".pdf":
            return FileResponse(
                target,
                media_type="application/pdf",
                filename=target.name,
                content_disposition_type="inline",
            )
        if not is_office_file(target):
            raise HTTPException(
                status_code=400,
                detail="PDF rendering is only supported for PDF and Office files",
            )
        try:
            pdf_path = convert_to_pdf(target)
        except OfficeConversionError as error:
            code = 503 if "not installed" in str(error) else 500
            raise HTTPException(status_code=code, detail=str(error)) from error
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            filename=f"{target.stem}.pdf",
            content_disposition_type="inline",
        )

    media_type = (
        "application/pdf"
        if target.suffix.lower() == ".pdf"
        else mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    )
    return FileResponse(
        target,
        media_type=media_type,
        filename=target.name,
        content_disposition_type="inline",
    )


@router.get("/api/file/preview")
def file_preview(
    path: str = "",
    scope: Optional[str] = None,
) -> dict:
    """Metadata or readable Markdown/text preview for the side-by-side viewer."""
    scope = resolve_scope(scope)
    if not scope:
        raise HTTPException(status_code=400, detail="no scope selected")
    try:
        root, target = resolve_safe_path(scope, path)
    except ContentError as error:
        code = 404 if "file not found" in str(error) else 400
        raise HTTPException(status_code=code, detail=str(error)) from error

    rel = target.relative_to(root).as_posix()
    ext = target.suffix.lower()
    stat = target.stat()
    if ext == ".pdf":
        return {
            "kind": "pdf",
            "path": rel,
            "name": target.name,
            "size": stat.st_size,
            "pdf_url": f"/api/file/raw?path={quote(rel, safe='')}",
        }

    is_office = is_office_file(target)
    if is_office and can_convert_office():
        return {
            "kind": "pdf",
            "path": rel,
            "name": target.name,
            "size": stat.st_size,
            "converted": True,
            "pdf_url": f"/api/file/raw?path={quote(rel, safe='')}&as_pdf=1",
        }

    try:
        data = get_manager().read(scope, rel)
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if data.get("encoding") == "utf-8":
        return {
            "kind": "markdown" if ext in {".md", ".markdown"} else "text",
            "path": rel,
            "name": target.name,
            "size": stat.st_size,
            "text": data.get("text", ""),
            "truncated": bool(data.get("truncated")),
        }

    chunks = cap_file_chunks(normalize_root(scope), rel)
    combined = _chunks_to_markdown(chunks) if chunks else ""
    if combined:
        payload = {
            "kind": "markdown",
            "path": rel,
            "name": target.name,
            "size": stat.st_size,
            "text": combined,
            "from_index": True,
        }
        if is_office:
            payload["libreoffice_missing"] = True
        return payload

    payload = {
        "kind": "unsupported",
        "path": rel,
        "name": target.name,
        "size": stat.st_size,
    }
    if is_office:
        payload["libreoffice_missing"] = True
    return payload


@router.get("/api/sources")
def sources(scope: Optional[str] = None) -> list[dict]:
    scope = resolve_scope(scope)
    return cap_sources(scope) if scope else []
