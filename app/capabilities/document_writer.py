"""Capability: Structured Brief -> Grounded Document Generation & DOCX/Markdown Export."""

from __future__ import annotations

import io
import json
import re
from datetime import date
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from app.capabilities.sources import file_chunks
from app.core.scope import normalize_root
from app.reasoning.generation import _generate, prompt_char_budget, resolve_generation_models
from app.tools.builtin.image_tools import available_images, view_image

_DOC_IMAGE_URL_PREFIX = "/api/documents/image/"
_MD_IMAGE_LINE_RE = re.compile(r"^!\[(.*?)\]\(([^)\s]+)\)$")
_DOC_IMAGE_ID_RE = re.compile(r"^(?:/api/documents/image/|index-image://)([0-9a-f]{32}_[A-Za-z0-9.\-]+_p\d+)$")

DOCUMENT_PRESETS: list[dict[str, Any]] = [
    {
        "id": "custom",
        "name": "Custom Document",
        "description": "Blank canvas with user-defined sections and metadata fields.",
        "default_sections": "",
        "default_tone": "",
        "default_length": "",
        "default_fields": [
            {"key": "Objective", "value": ""},
            {"key": "Constraints / Notes", "value": ""},
        ],
    },
    {
        "id": "report",
        "name": "Analytical Report",
        "description": "Structured research or business report with findings and recommendations.",
        "default_sections": "Executive Summary, Background, Key Findings, Analysis & Discussion, Recommendations",
        "default_tone": "Professional, objective, evidence-driven",
        "default_length": "Standard (3-5 pages)",
        "default_fields": [
            {"key": "Client / Stakeholder", "value": ""},
            {"key": "Objective", "value": ""},
            {"key": "Time Period / Scope", "value": ""},
        ],
    },
    {
        "id": "executive_summary",
        "name": "Executive Summary",
        "description": "Concise decision brief highlighting bottom-line metrics, risks, and actions.",
        "default_sections": "Overview, Headline Metrics, Key Insights, Risks & Mitigations, Next Steps",
        "default_tone": "Crisp, executive, action-oriented",
        "default_length": "Short (1-2 pages)",
        "default_fields": [
            {"key": "Decision Maker", "value": ""},
            {"key": "Decision Needed", "value": ""},
            {"key": "Key Metrics", "value": ""},
        ],
    },
    {
        "id": "proposal",
        "name": "Project Proposal",
        "description": "Persuasive proposal covering problem statement, scope, timeline, and budget.",
        "default_sections": "Problem Statement, Proposed Approach, Deliverables, Timeline & Milestones, Budget & Risks",
        "default_tone": "Persuasive, clear, structured",
        "default_length": "Standard (3-5 pages)",
        "default_fields": [
            {"key": "Client / Stakeholder", "value": ""},
            {"key": "Objective", "value": ""},
            {"key": "Key Constraints", "value": ""},
        ],
    },
    {
        "id": "technical_spec",
        "name": "Technical Specification",
        "description": "Engineering design doc detailing architecture, interfaces, and tradeoffs.",
        "default_sections": "Context & Goals, Architecture Overview, Data & API Design, Edge Cases & Security, Rollout Plan",
        "default_tone": "Precise, technical, concise",
        "default_length": "Detailed (5+ pages)",
        "default_fields": [
            {"key": "System / Component", "value": ""},
            {"key": "Target Version", "value": ""},
            {"key": "Dependencies", "value": ""},
        ],
    },
    {
        "id": "memo",
        "name": "Internal Memo",
        "description": "Short operational update or policy memo for quick internal alignment.",
        "default_sections": "Summary, Context, Key Updates, Action Required",
        "default_tone": "Direct, clear, informative",
        "default_length": "Short (1-2 pages)",
        "default_fields": [
            {"key": "To", "value": ""},
            {"key": "From", "value": ""},
            {"key": "Action Required", "value": ""},
        ],
    },
]

_PRESET_MAP = {p["id"]: p for p in DOCUMENT_PRESETS}


def list_presets() -> list[dict[str, Any]]:
    """Return all built-in document brief presets."""
    return [dict(p) for p in DOCUMENT_PRESETS]


def safe_filename(title: str, ext: str) -> str:
    """Return a clean filesystem-safe filename with the requested extension."""
    clean_ext = ext.lstrip(".").lower() or "docx"
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", (title or "").strip().lower()).strip("-")
    return f"{slug[:80] or 'document'}.{clean_ext}"


def _strip_outer_fence(text: str) -> str:
    """Remove an outer triple-backtick wrapper if the LLM wrapped the whole output."""
    stripped = (text or "").strip()
    match = re.match(r"^```(?:markdown|md|json)?\s*\n(.*)\n```\s*$", stripped, re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else stripped


def _parse_json_object(raw: str) -> dict[str, Any]:
    """Best-effort JSON object parser tolerating markdown fences and surrounding prose."""
    cleaned = _strip_outer_fence(raw)
    for candidate in (cleaned,):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {}


def _normalize_metadata(raw: dict[str, Any] | None) -> dict[str, str]:
    """Normalize known metadata keys into trimmed strings."""
    meta = raw or {}
    doc_type = str(meta.get("doc_type") or "custom").strip() or "custom"
    preset = _PRESET_MAP.get(doc_type)
    return {
        "doc_type": doc_type,
        "doc_type_label": preset["name"] if preset else doc_type.replace("_", " ").title(),
        "title": str(meta.get("title") or "").strip() or "Untitled Document",
        "author": str(meta.get("author") or "").strip(),
        "date": str(meta.get("date") or "").strip() or date.today().isoformat(),
        "language": str(meta.get("language") or "").strip() or "Auto",
        "audience": str(meta.get("audience") or "").strip(),
        "tone": str(meta.get("tone") or "").strip(),
        "length": str(meta.get("length") or "").strip(),
        "sections": str(meta.get("sections") or "").strip(),
    }


def _normalize_fields(raw_fields: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Keep non-empty custom key/value pairs from the user table."""
    normalized: list[dict[str, str]] = []
    for item in raw_fields or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        val = str(item.get("value") or "").strip()
        if key or val:
            normalized.append({"key": key or "Note", "value": val})
    return normalized


def _gather_source_context(scope: str, paths: list[str], char_budget: int) -> tuple[str, list[str]]:
    """Collect excerpts from selected indexed files within ``char_budget``."""
    if not scope or not paths or char_budget <= 0:
        return ("", [])
    root = normalize_root(scope)
    per_file = max(1200, char_budget // max(1, len(paths)))
    blocks: list[str] = []
    used: list[str] = []
    total = 0

    for rel_path in paths:
        chunks = file_chunks(root, rel_path)
        if not chunks:
            continue
        text = "\n\n".join((c.get("text") or "").strip() for c in chunks if (c.get("text") or "").strip())
        if not text:
            continue
        excerpt = text[:per_file]
        if len(text) > per_file:
            excerpt += "\n[... truncated ...]"
        blocks.append(f'<source path="{rel_path}">\n{excerpt}\n</source>')
        used.append(rel_path)
        total += len(excerpt)
        if total >= char_budget:
            break

    return ("\n\n".join(blocks), used)


def autofill_brief(
    scope: str,
    paths: list[str],
    doc_type: str = "custom",
    model: str | None = None,
) -> dict[str, Any]:
    """Inspect selected source documents and suggest brief metadata + custom fields."""
    models_chain = resolve_generation_models(model)
    budget = min(12000, max(3000, prompt_char_budget(1024, models=models_chain)))
    context, used = _gather_source_context(scope, paths, budget)
    if not context:
        return {"error": "No indexed content found in the selected files."}

    preset = _PRESET_MAP.get(doc_type, _PRESET_MAP["report"])
    suggested_keys = [f["key"] for f in preset.get("default_fields", []) if f.get("key")]
    prompt = (
        f"You are preparing a structured document brief for a '{preset['name']}'.\n"
        f"Inspect the indexed source excerpts below and extract factual metadata.\n"
        f"Return ONLY a JSON object with these keys:\n"
        f'- "title": concise proposed document title in the dominant source language\n'
        f'- "language": dominant language name (e.g., "English", "Vietnamese")\n'
        f'- "audience": likely target audience\n'
        f'- "tone": writing tone (e.g., "{preset.get("default_tone", "Professional")}")\n'
        f'- "sections": comma-separated list of 4-6 recommended section headings\n'
        f'- "custom_fields": array of up to 6 {{"key": str, "value": str}} items with concrete facts '
        f"from the sources (start with relevant keys from {suggested_keys} if applicable).\n\n"
        f"Sources:\n{context}"
    )
    raw = _generate(prompt, models=models_chain, max_tokens=1024)
    parsed = _parse_json_object(raw)
    if not parsed:
        return {"error": "Model did not return valid JSON metadata."}

    fields = _normalize_fields(parsed.get("custom_fields"))[:6]
    return {
        "title": str(parsed.get("title") or "").strip(),
        "language": str(parsed.get("language") or "Auto").strip() or "Auto",
        "audience": str(parsed.get("audience") or "").strip(),
        "tone": str(parsed.get("tone") or preset.get("default_tone") or "").strip(),
        "sections": str(parsed.get("sections") or preset.get("default_sections") or "").strip(),
        "custom_fields": fields,
        "sources_used": used,
    }


def _format_brief_for_prompt(
    meta: dict[str, str],
    fields: list[dict[str, str]],
    instructions: str,
    *,
    has_explicit_title: bool = True,
) -> str:
    """Format the main user prompt, concise metadata, and custom key-value table."""
    sections: list[str] = []
    if instructions.strip():
        sections.append(f"### User Request\n{instructions.strip()}")

    meta_lines = [
        "### Document Metadata",
        f"- Document Type: {meta['doc_type_label']}",
        f"- Date: {meta['date']}",
        f"- Language: {meta['language']}",
    ]
    if meta["length"]:
        meta_lines.append(f"- Target Length: {meta['length']}")
    if has_explicit_title and meta["title"] and meta["title"] != "Untitled Document":
        meta_lines.insert(2, f"- Title: {meta['title']}")
    if meta["author"]:
        meta_lines.append(f"- Author: {meta['author']}")
    if meta["audience"]:
        meta_lines.append(f"- Target Audience: {meta['audience']}")
    if meta["tone"]:
        meta_lines.append(f"- Tone: {meta['tone']}")
    if meta["sections"]:
        meta_lines.append(f"- Required Sections: {meta['sections']}")
    sections.append("\n".join(meta_lines))

    if fields:
        table_lines = [
            "### User Metadata & Specification Table (Authoritative)",
            "| Field | Value |",
            "| --- | --- |",
        ]
        for row in fields:
            val = row["value"] or "(unspecified)"
            table_lines.append(f"| {row['key']} | {val} |")
        sections.append("\n".join(table_lines))

    return "\n\n".join(sections)


def list_available_images(scope: str, paths: list[str] | None = None, limit: int = 24) -> list[dict[str, str]]:
    """Return existing extracted images under ``data/index`` for the selected files."""
    if not scope:
        return []
    result: list[dict[str, str]] = []
    for item in available_images(scope, paths):
        image_id = str(item.get("image_id") or "").strip()
        if not image_id:
            continue
        record = view_image(image_id=image_id)
        if not record or not record.get("abs_path"):
            continue
        result.append(
            {
                "image_id": image_id,
                "caption": str(item.get("caption") or record.get("caption") or "").strip(),
                "file_name": str(item.get("file_name") or "").strip(),
                "path": str(item.get("path") or "").strip(),
                "url": f"{_DOC_IMAGE_URL_PREFIX}{image_id}",
            }
        )
        if len(result) >= limit:
            break
    return result


def _resolve_doc_image(target: str) -> str | None:
    """Resolve ``/api/documents/image/<id>`` or ``index-image://<id>`` to an existing file path."""
    match = _DOC_IMAGE_ID_RE.match((target or "").strip())
    if not match:
        return None
    record = view_image(image_id=match.group(1))
    if not record:
        return None
    abs_path = str(record.get("abs_path") or "").strip()
    return abs_path or None


def generate_document(
    scope: str,
    paths: list[str],
    metadata: dict[str, Any],
    custom_fields: list[dict[str, Any]],
    instructions: str = "",
    model: str | None = None,
) -> dict[str, Any]:
    """Generate an editable Markdown document grounded in selected sources + user brief."""
    has_explicit_title = bool(str((metadata or {}).get("title") or "").strip())
    norm_meta = _normalize_metadata(metadata)
    norm_fields = _normalize_fields(custom_fields)
    models_chain = resolve_generation_models(model)
    char_budget = max(4000, prompt_char_budget(4096, models=models_chain) - 4000)
    context, used = _gather_source_context(scope, paths, char_budget)
    images = list_available_images(scope, paths)

    image_rule = ""
    if images:
        image_rule = (
            "\n6. When relevant, embed figures from `Available Source Images` on their own line using exact Markdown "
            "syntax `![short caption](/api/documents/image/<image_id>)`. Never invent image IDs or external image URLs."
        )

    system_prompt = (
        "You are an expert technical and business writer. Draft a polished, well-structured Markdown document "
        "strictly following the user's request, Document Metadata, and User Metadata & Specification Table.\n"
        "Rules:\n"
        "1. Treat every entry in the Metadata and User Specification Table as authoritative fact/constraint.\n"
        "2. Use `##` for top-level sections, `###` for subsections, concise paragraphs, bullet lists, and Markdown tables.\n"
        "3. Do NOT output a separate title page, YAML frontmatter, or repeat the full metadata table at the top — "
        "cover metadata is automatically placed on the exported document.\n"
        "4. When `<source>` materials are provided, ground all claims, metrics, and dates in them and cite `[filename]`. "
        "Never invent numbers or facts not in the brief or sources.\n"
        "5. Match the requested language (`Auto` means match the dominant language of the brief/sources)."
        f"{image_rule}"
    )

    brief_block = _format_brief_for_prompt(
        norm_meta, norm_fields, instructions, has_explicit_title=has_explicit_title
    )
    source_block = f"\n\n### Grounded Source Excerpts\n{context}" if context else (
        "\n\n### Grounded Source Excerpts\n(No source files selected — draft solely from the user brief.)"
    )
    image_block = ""
    if images:
        img_lines = [
            f"- image_id: {img['image_id']} | source: {img['file_name']} | caption: {img['caption'] or '(no caption)'}"
            for img in images
        ]
        image_block = "\n\n### Available Source Images\n" + "\n".join(img_lines)
    prompt = f"{brief_block}{source_block}{image_block}\n\nWrite the complete Markdown body now:"

    raw = _generate(
        prompt,
        models=models_chain,
        max_tokens=4096,
        system=system_prompt,
    )
    markdown = _strip_outer_fence(raw)
    if not markdown:
        return {"error": "Model returned an empty document."}

    if not has_explicit_title:
        heading_match = re.search(r"^#{1,2}\s+(.+?)\s*$", markdown, re.MULTILINE)
        if heading_match:
            derived = heading_match.group(1).strip()
            if derived:
                norm_meta["title"] = derived

    return {
        "markdown": markdown,
        "title": norm_meta["title"],
        "metadata": norm_meta,
        "custom_fields": norm_fields,
        "sources_used": used,
        "available_images": images,
    }


def _metadata_rows(meta: dict[str, str], fields: list[dict[str, str]]) -> list[tuple[str, str]]:
    """Collect non-empty metadata & custom table rows to display on cover/export."""
    rows: list[tuple[str, str]] = [("Document Type", meta["doc_type_label"]), ("Date", meta["date"])]
    if meta["author"]:
        rows.append(("Author", meta["author"]))
    if meta["audience"]:
        rows.append(("Audience", meta["audience"]))
    if meta["tone"]:
        rows.append(("Tone", meta["tone"]))
    for item in fields:
        if item["value"]:
            rows.append((item["key"], item["value"]))
    return rows


def render_markdown_export(
    markdown_text: str,
    metadata: dict[str, Any],
    custom_fields: list[dict[str, Any]],
) -> bytes:
    """Combine document cover metadata + edited Markdown body into UTF-8 ``.md`` bytes."""
    meta = _normalize_metadata(metadata)
    fields = _normalize_fields(custom_fields)
    rows = _metadata_rows(meta, fields)

    lines = [f"# {meta['title']}", ""]
    if rows:
        lines.extend(["| Metadata | Value |", "| --- | --- |"])
        for key, val in rows:
            lines.append(f"| {key} | {val} |")
        lines.extend(["", "---", ""])
    lines.append((markdown_text or "").strip())
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


# --------------------------------------------------------------------------- #
# Deterministic Markdown -> DOCX Renderer (python-docx)

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|(?<!\*)\*[^*\n]+\*(?!\*)|\[[^\]]+\]\([^)]+\))"
)
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, color: str = "D1D5DB") -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        elem = OxmlElement(f"w:{edge}")
        elem.set(qn("w:val"), "single")
        elem.set(qn("w:sz"), "4")
        elem.set(qn("w:space"), "0")
        elem.set(qn("w:color"), color)
        borders.append(elem)
    tbl_pr.append(borders)


def _add_bottom_border(paragraph, color: str = "CBD5E1") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color)
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_inline_runs(paragraph, text: str, *, base_bold: bool = False, color: RGBColor | None = None) -> None:
    """Parse ``**bold**``, ``*italic*``, `` `code` ``, and ``[label](url)`` into Word runs."""
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            run = paragraph.add_run(text[pos : match.start()])
            run.bold = base_bold
            if color:
                run.font.color.rgb = color
        token = match.group(0)
        if token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
            run.bold = base_bold
        elif (token.startswith("**") and token.endswith("**")) or (token.startswith("__") and token.endswith("__")):
            run = paragraph.add_run(token[2:-2])
            run.bold = True
            if color:
                run.font.color.rgb = color
        elif token.startswith("*") and token.endswith("*"):
            run = paragraph.add_run(token[1:-1])
            run.italic = True
            run.bold = base_bold
            if color:
                run.font.color.rgb = color
        elif token.startswith("[") and "](" in token:
            label = token[1 : token.index("](")]
            run = paragraph.add_run(label)
            run.underline = True
            run.font.color.rgb = RGBColor(0x25, 0x63, 0xEB)
        pos = match.end()

    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        run.bold = base_bold
        if color:
            run.font.color.rgb = color


def _split_md_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _add_styled_table(doc: Document, headers: list[str], rows: list[list[str]]) -> None:
    cols = max(1, len(headers), *(len(r) for r in rows)) if rows else max(1, len(headers))
    table = doc.add_table(rows=1 + len(rows), cols=cols)
    table.autofit = True
    _set_table_borders(table)

    for col_idx in range(cols):
        cell = table.rows[0].cells[col_idx]
        _set_cell_shading(cell, "EEF2FF")
        _set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(1)
        text = headers[col_idx] if col_idx < len(headers) else ""
        _add_inline_runs(p, text, base_bold=True, color=RGBColor(0x1E, 0x29, 0x3B))

    for row_idx, row in enumerate(rows, start=1):
        for col_idx in range(cols):
            cell = table.rows[row_idx].cells[col_idx]
            if row_idx % 2 == 0:
                _set_cell_shading(cell, "F8FAFC")
            _set_cell_margins(cell)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            text = row[col_idx] if col_idx < len(row) else ""
            _add_inline_runs(p, text)


def _add_cover_metadata(doc: Document, meta: dict[str, str], fields: list[dict[str, str]]) -> None:
    """Write cover title, subtitle, and structured metadata table."""
    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_before = Pt(0)
    title_p.paragraph_format.space_after = Pt(4)
    title_run = title_p.add_run(meta["title"])
    title_run.bold = True
    title_run.font.size = Pt(20)
    title_run.font.color.rgb = RGBColor(0x11, 0x18, 0x27)

    subtitle_parts = [p for p in (meta["doc_type_label"], meta["author"], meta["date"]) if p]
    if subtitle_parts:
        sub_p = doc.add_paragraph()
        sub_p.paragraph_format.space_after = Pt(10)
        sub_run = sub_p.add_run("  ·  ".join(subtitle_parts))
        sub_run.font.size = Pt(10)
        sub_run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)

    extra_rows = _metadata_rows(meta, fields)
    # Show the metadata table if user supplied custom fields or audience/tone.
    has_rich_meta = bool(fields or meta["audience"] or meta["tone"])
    if has_rich_meta and extra_rows:
        table = doc.add_table(rows=len(extra_rows), cols=2)
        table.autofit = True
        _set_table_borders(table, color="E2E8F0")
        for idx, (k, v) in enumerate(extra_rows):
            c0, c1 = table.rows[idx].cells[0], table.rows[idx].cells[1]
            c0.width = Inches(2.0)
            c1.width = Inches(4.5)
            _set_cell_shading(c0, "F3F4F6")
            _set_cell_margins(c0, top=60, bottom=60, left=100, right=100)
            _set_cell_margins(c1, top=60, bottom=60, left=100, right=100)
            p0 = c0.paragraphs[0]
            p0.paragraph_format.space_after = Pt(0)
            r0 = p0.add_run(k)
            r0.bold = True
            r0.font.size = Pt(9.5)
            r0.font.color.rgb = RGBColor(0x37, 0x41, 0x51)
            p1 = c1.paragraphs[0]
            p1.paragraph_format.space_after = Pt(0)
            r1 = p1.add_run(v)
            r1.font.size = Pt(9.5)
            r1.font.color.rgb = RGBColor(0x1F, 0x29, 0x37)

    divider = doc.add_paragraph()
    divider.paragraph_format.space_before = Pt(4)
    divider.paragraph_format.space_after = Pt(10)
    _add_bottom_border(divider)


def render_docx_bytes(
    markdown_text: str,
    metadata: dict[str, Any],
    custom_fields: list[dict[str, Any]],
) -> bytes:
    """Render edited Markdown + structured brief metadata into a styled ``.docx`` file."""
    meta = _normalize_metadata(metadata)
    fields = _normalize_fields(custom_fields)

    doc = Document()
    doc.core_properties.title = meta["title"]
    if meta["author"]:
        doc.core_properties.author = meta["author"]

    for section in doc.sections:
        section.top_margin = Inches(0.85)
        section.bottom_margin = Inches(0.85)
        section.left_margin = Inches(0.95)
        section.right_margin = Inches(0.95)
        footer_p = section.footer.paragraphs[0]
        footer_p.text = meta["title"]
        footer_p.paragraph_format.space_before = Pt(0)
        if footer_p.runs:
            footer_p.runs[0].font.size = Pt(8.5)
            footer_p.runs[0].font.color.rgb = RGBColor(0x9C, 0xA3, 0xAF)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor(0x1F, 0x29, 0x37)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.space_after = Pt(5)

    _add_cover_metadata(doc, meta, fields)

    lines = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            buf: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.2)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run("\n".join(buf))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            continue

        # Standalone indexed image ![caption](/api/documents/image/<id>)
        img_m = _MD_IMAGE_LINE_RE.match(stripped)
        if img_m:
            alt, target = img_m.group(1).strip(), img_m.group(2).strip()
            abs_path = _resolve_doc_image(target)
            inserted = False
            if abs_path:
                pic_p = doc.add_paragraph()
                pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                pic_p.paragraph_format.space_before = Pt(6)
                pic_p.paragraph_format.space_after = Pt(2 if alt else 6)
                try:
                    pic_p.add_run().add_picture(abs_path, width=Inches(5.6))
                    inserted = True
                except Exception:
                    pic_p.clear()
            if alt:
                cap_p = doc.add_paragraph()
                cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cap_p.paragraph_format.space_after = Pt(6)
                cap_run = cap_p.add_run(alt if inserted else f"[Figure: {alt}]")
                cap_run.italic = True
                cap_run.font.size = Pt(9)
                cap_run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)
            i += 1
            continue

        # Headings (# .. ####)
        heading_m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading_m:
            level = min(4, len(heading_m.group(1)))
            h_p = doc.add_heading("", level=level)
            _add_inline_runs(h_p, heading_m.group(2).strip())
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^([-*_])\1{2,}$", stripped):
            hr_p = doc.add_paragraph()
            _add_bottom_border(hr_p)
            i += 1
            continue

        # Markdown pipe table
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_md_row(line)
            rows: list[list[str]] = []
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_md_row(lines[i]))
                i += 1
            _add_styled_table(doc, headers, rows)
            spacer = doc.add_paragraph()
            spacer.paragraph_format.space_after = Pt(4)
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            qp = doc.add_paragraph()
            qp.paragraph_format.left_indent = Inches(0.3)
            run = qp.add_run(" ".join(quote_lines))
            run.italic = True
            run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)
            continue

        # Bullet list
        bullet_m = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if bullet_m:
            bp = doc.add_paragraph(style="List Bullet")
            bp.paragraph_format.space_after = Pt(3)
            _add_inline_runs(bp, bullet_m.group(1).strip())
            i += 1
            continue

        # Numbered list
        num_m = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if num_m:
            np = doc.add_paragraph(style="List Number")
            np.paragraph_format.space_after = Pt(3)
            _add_inline_runs(np, num_m.group(1).strip())
            i += 1
            continue

        # Normal paragraph (coalesce consecutive non-special lines)
        para_lines = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i]
            ns = nxt.strip()
            if (
                not ns
                or ns.startswith(("```", "#", ">"))
                or re.match(r"^([-*_])\1{2,}$", ns)
                or re.match(r"^\s*[-*+]\s+", nxt)
                or re.match(r"^\s*\d+[.)]\s+", nxt)
                or _MD_IMAGE_LINE_RE.match(ns)
                or ("|" in nxt and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(ns)
            i += 1
        p = doc.add_paragraph()
        _add_inline_runs(p, " ".join(para_lines))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
