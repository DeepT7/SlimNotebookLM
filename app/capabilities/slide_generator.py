"""Capability: Grounded Slide Deck Generation (Structured JSON) & 16:9 PPTX Export."""

from __future__ import annotations

import io
import re
from functools import lru_cache
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

from app.capabilities.document_writer import (
    _DOC_IMAGE_URL_PREFIX,
    _gather_source_context,
    _parse_json_object,
    list_available_images,
    safe_filename,
)
from app.reasoning.generation import _generate, prompt_char_budget, resolve_generation_models
from app.tools.builtin.image_tools import view_image

SLIDE_WIDTH = Inches(13.333)
SLIDE_HEIGHT = Inches(7.5)
MARGIN_X = Inches(0.75)
CONTENT_WIDTH = Inches(11.833)
FONT_FAMILY = "Calibri"

VALID_LAYOUTS: tuple[str, ...] = (
    "title",
    "section",
    "bullets",
    "two_column",
    "image_right",
    "table",
    "key_takeaways",
)

SLIDE_THEMES: list[dict[str, Any]] = [
    {
        "id": "clean_light",
        "name": "Clean Light",
        "description": "Crisp white canvas with electric blue accents.",
        "colors": {
            "bg": "FFFFFF",
            "surface": "F3F4F6",
            "text": "111827",
            "muted": "4B5563",
            "accent": "2563EB",
            "border": "E5E7EB",
            "accent_text": "FFFFFF",
        },
    },
    {
        "id": "modern_dark",
        "name": "Modern Dark",
        "description": "Deep slate canvas with luminous sky accents.",
        "colors": {
            "bg": "0F172A",
            "surface": "1E293B",
            "text": "F8FAFC",
            "muted": "94A3B8",
            "accent": "38BDF8",
            "border": "334155",
            "accent_text": "0F172A",
        },
    },
    {
        "id": "corporate_blue",
        "name": "Corporate Blue",
        "description": "Executive cool-white slides with deep navy accents.",
        "colors": {
            "bg": "F8FAFC",
            "surface": "EFF6FF",
            "text": "1E293B",
            "muted": "475569",
            "accent": "1E3A8A",
            "border": "CBD5E1",
            "accent_text": "FFFFFF",
        },
    },
    {
        "id": "warm_minimal",
        "name": "Warm Minimal",
        "description": "Soft stone canvas with terracotta accents.",
        "colors": {
            "bg": "FAF8F5",
            "surface": "F5F0E8",
            "text": "1C1917",
            "muted": "57534E",
            "accent": "C2410C",
            "border": "E7E0D6",
            "accent_text": "FFFFFF",
        },
    },
]

_THEME_MAP: dict[str, dict[str, Any]] = {t["id"]: t for t in SLIDE_THEMES}
_BOLD_RE = re.compile(r"(\*\*[^*]+\*\*)")


def _get_theme(theme_id: str | None) -> dict[str, Any]:
    key = str(theme_id or "clean_light").strip().lower()
    return _THEME_MAP.get(key, SLIDE_THEMES[0])


def list_themes() -> list[dict[str, Any]]:
    """Return built-in slide themes with ``#``-prefixed hex colors for UI previews."""
    return [
        {
            "id": theme["id"],
            "name": theme["name"],
            "description": theme["description"],
            "colors": {k: f"#{v}" for k, v in theme["colors"].items()},
        }
        for theme in SLIDE_THEMES
    ]


def _clean_str_list(raw: Any, *, limit: int = 8) -> list[str]:
    if not isinstance(raw, list):
        return []
    items: list[str] = []
    for entry in raw:
        text = str(entry or "").strip()
        if text:
            items.append(text)
        if len(items) >= limit:
            break
    return items


def _clean_table(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"headers": [], "rows": []}
    headers = [str(h or "").strip() for h in (raw.get("headers") or []) if h is not None]
    rows_raw = raw.get("rows") or []
    rows: list[list[str]] = []
    if isinstance(rows_raw, list):
        for r in rows_raw[:8]:
            if isinstance(r, list):
                rows.append([str(c if c is not None else "").strip() for c in r])
    col_count = max(len(headers), *(len(r) for r in rows)) if rows else len(headers)
    if col_count == 0:
        return {"headers": [], "rows": []}
    headers = (headers + [""] * col_count)[:col_count]
    norm_rows = [(r + [""] * col_count)[:col_count] for r in rows]
    return {"headers": headers, "rows": norm_rows}


def _normalize_slide(raw: Any, valid_image_ids: set[str] | None = None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    layout = str(raw.get("layout") or "bullets").strip().lower()
    if layout not in VALID_LAYOUTS:
        layout = "bullets"

    heading = str(raw.get("heading") or "").strip()
    subtitle = str(raw.get("subtitle") or "").strip()
    bullets = _clean_str_list(raw.get("bullets"), limit=8)
    left_title = str(raw.get("left_title") or "").strip()
    right_title = str(raw.get("right_title") or "").strip()
    left_bullets = _clean_str_list(raw.get("left_bullets"), limit=6)
    right_bullets = _clean_str_list(raw.get("right_bullets"), limit=6)
    table = _clean_table(raw.get("table"))
    caption = str(raw.get("caption") or "").strip()
    speaker_notes = str(raw.get("speaker_notes") or "").strip()

    image_id = str(raw.get("image_id") or "").strip()
    if valid_image_ids is not None and image_id and image_id not in valid_image_ids:
        image_id = ""
    image_url = f"{_DOC_IMAGE_URL_PREFIX}{image_id}" if image_id else ""

    return {
        "layout": layout,
        "heading": heading or "Untitled Slide",
        "subtitle": subtitle,
        "bullets": bullets,
        "left_title": left_title,
        "right_title": right_title,
        "left_bullets": left_bullets,
        "right_bullets": right_bullets,
        "table": table,
        "image_id": image_id,
        "image_url": image_url,
        "caption": caption,
        "speaker_notes": speaker_notes,
    }


def _normalize_deck(raw_deck: dict[str, Any], valid_image_ids: set[str] | None = None) -> dict[str, Any]:
    """Validate and normalize a structured slide deck dictionary."""
    title = str(raw_deck.get("title") or "").strip() or "Untitled Presentation"
    subtitle = str(raw_deck.get("subtitle") or "").strip()

    slides: list[dict[str, Any]] = []
    for item in raw_deck.get("slides") or []:
        norm = _normalize_slide(item, valid_image_ids=valid_image_ids)
        if norm:
            slides.append(norm)

    if not slides or slides[0]["layout"] != "title":
        slides.insert(0, _normalize_slide({"layout": "title", "heading": title, "subtitle": subtitle}))
    elif not slides[0]["heading"] or slides[0]["heading"] == "Untitled Slide":
        slides[0]["heading"] = title

    return {
        "title": title,
        "subtitle": subtitle,
        "slides": slides,
    }


def generate_slides(
    scope: str,
    paths: list[str],
    instructions: str = "",
    language: str = "English",
    theme: str = "clean_light",
    slide_count: int | None = None,
    audience: str = "",
    include_notes: bool = True,
    model: str | None = None,
) -> dict[str, Any]:
    """Generate a structured, grounded JSON slide deck from selected sources and user brief."""
    norm_theme = _get_theme(theme)["id"]
    lang = (language or "English").strip() or "English"
    target_slides = max(3, min(30, int(slide_count))) if slide_count is not None else None

    models_chain = resolve_generation_models(model)
    char_budget = max(4000, prompt_char_budget(4096, models=models_chain) - 4000)
    context, used = _gather_source_context(scope, paths, char_budget)
    images = list_available_images(scope, paths)
    valid_image_ids = {img["image_id"] for img in images if img.get("image_id")}

    image_instruction = ""
    if images:
        image_instruction = (
            '- When visually helpful, use `"layout": "image_right"` with an exact `image_id` from '
            "`Available Source Images` and a brief `caption`. Never invent image IDs.\n"
        )
    else:
        image_instruction = "- Do NOT use `image_right` layout because no source images are available.\n"

    notes_instruction = (
        '- Include concise `speaker_notes` (1-3 sentences) on each slide for the presenter.\n'
        if include_notes
        else '- Set `"speaker_notes": ""` on every slide.\n'
    )

    count_rule = (
        f"- Generate exactly {target_slides} slides (including the opening `title` slide).\n"
        if target_slides
        else "- Target 6 to 10 slides total (including the opening `title` slide).\n"
    )

    system_prompt = (
        "You are an expert presentation designer. Output ONLY a single valid JSON object representing "
        "a clean, executive-ready 16:9 slide deck. Do NOT include markdown prose outside the JSON.\n\n"
        "JSON schema:\n"
        "{\n"
        '  "title": "Deck title",\n'
        '  "subtitle": "Concise subtitle or context",\n'
        '  "slides": [\n'
        "    {\n"
        '      "layout": "title" | "section" | "bullets" | "two_column" | "image_right" | "table" | "key_takeaways",\n'
        '      "heading": "Slide title",\n'
        '      "subtitle": "Optional subtitle (for title/section slides)",\n'
        '      "bullets": ["**Bold lead-in:** concise point (<= 18 words)"],\n'
        '      "left_title": "Left column header (for two_column)",\n'
        '      "left_bullets": ["..."],\n'
        '      "right_title": "Right column header (for two_column)",\n'
        '      "right_bullets": ["..."],\n'
        '      "table": {"headers": ["Col A", "Col B"], "rows": [["v1", "v2"]]},\n'
        '      "image_id": "exact id from Available Source Images (for image_right)",\n'
        '      "caption": "Short figure caption (for image_right)",\n'
        '      "speaker_notes": "Presenter talking points"\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "Design rules:\n"
        "- Slide 1 MUST have `\"layout\": \"title\"`.\n"
        f"{count_rule}"
        "- Keep slides scannable: 3-5 concise bullets per slide, <= 18 words per bullet.\n"
        "- Mix layouts naturally (`bullets`, `two_column`, `table`, `section`, `key_takeaways`, and `image_right` when images exist).\n"
        "- For `key_takeaways`, provide 2-4 crisp bullet takeaways.\n"
        "- For `table`, provide compact tables (<= 5 columns, <= 6 data rows).\n"
        f"{image_instruction}"
        f"{notes_instruction}"
        "- Ground all claims, numbers, and dates in `<source>` materials when provided. Never fabricate facts.\n"
        f"- Write all slide content and speaker notes in **{lang}**."
    )

    brief_lines = []
    if instructions.strip():
        brief_lines.append(f"### Presentation Request\n{instructions.strip()}")
    meta_lines = [
        "### Presentation Options",
        f"- Language: {lang}",
    ]
    if target_slides:
        meta_lines.append(f"- Target Slide Count: {target_slides}")
    if audience.strip():
        meta_lines.append(f"- Audience: {audience.strip()}")
    brief_lines.append("\n".join(meta_lines))

    if context:
        brief_lines.append(f"### Grounded Source Excerpts\n{context}")
    else:
        brief_lines.append(
            "### Grounded Source Excerpts\n(No source files selected — create slides solely from the user request.)"
        )

    if images:
        img_lines = [
            f"- image_id: {img['image_id']} | source: {img['file_name']} | caption: {img['caption'] or '(no caption)'}"
            for img in images
        ]
        brief_lines.append("### Available Source Images\n" + "\n".join(img_lines))

    prompt = "\n\n".join(brief_lines) + "\n\nReturn the JSON slide deck now:"
    raw = _generate(prompt, models=models_chain, max_tokens=4096, system=system_prompt)
    parsed = _parse_json_object(raw)
    if not parsed or not isinstance(parsed.get("slides"), list) or not parsed.get("slides"):
        return {"error": "Model did not return valid slide deck JSON."}

    deck = _normalize_deck(parsed, valid_image_ids=valid_image_ids)
    return {
        "deck": deck,
        "theme": norm_theme,
        "sources_used": used,
        "available_images": images,
    }


# --------------------------------------------------------------------------- #
# Deterministic 16:9 PPTX Renderer (python-pptx)

@lru_cache(maxsize=64)
def _rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color.lstrip("#"))


def _set_slide_bg(slide, fill_hex: str) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(fill_hex)


def _add_rect(
    slide,
    left,
    top,
    width,
    height,
    fill_hex: str,
    *,
    border_hex: str | None = None,
    border_pt: float = 1.0,
    rounded: bool = False,
):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, left, top, width, height)
    shape.shadow.inherit = False
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(fill_hex)
    if border_hex:
        shape.line.color.rgb = _rgb(border_hex)
        shape.line.width = Pt(border_pt)
    else:
        shape.line.fill.background()
    if rounded and shape.adjustments:
        shape.adjustments[0] = 0.05
    return shape


def _add_inline_runs(
    paragraph,
    text: str,
    font_size: int,
    color_hex: str,
    *,
    base_bold: bool = False,
    italic: bool = False,
) -> None:
    """Render plain text with ``**bold**`` inline emphasis into python-pptx runs."""
    parts = _BOLD_RE.split(text or "")
    for part in parts:
        if not part:
            continue
        is_bold = base_bold
        content = part
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            is_bold = True
            content = part[2:-2]
        run = paragraph.add_run()
        run.text = content
        run.font.name = FONT_FAMILY
        run.font.size = Pt(font_size)
        run.font.bold = is_bold
        run.font.italic = italic
        run.font.color.rgb = _rgb(color_hex)


def _new_text_frame(slide, left, top, width, height, *, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(left, top, width, height)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0)
    return tf


def _add_text_box(
    slide,
    left,
    top,
    width,
    height,
    text: str,
    font_size: int,
    color_hex: str,
    *,
    bold: bool = False,
    italic: bool = False,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
):
    tf = _new_text_frame(slide, left, top, width, height, anchor=anchor)
    p = tf.paragraphs[0]
    p.alignment = align
    _add_inline_runs(p, text, font_size, color_hex, base_bold=bold, italic=italic)
    return tf


def _add_bullets_box(
    slide,
    left,
    top,
    width,
    height,
    bullets: list[str],
    colors: dict[str, str],
    *,
    font_size: int | None = None,
    space_after_pt: int = 12,
):
    tf = _new_text_frame(slide, left, top, width, height)

    items = bullets or []
    if font_size is None:
        total_chars = sum(len(b) for b in items)
        if len(items) > 6 or total_chars > 520:
            font_size = 14
        elif len(items) > 5 or total_chars > 360:
            font_size = 15
        else:
            font_size = 18

    for idx, item in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after_pt)
        p.line_spacing = 1.22
        marker = p.add_run()
        marker.text = "•  "
        marker.font.name = FONT_FAMILY
        marker.font.size = Pt(font_size)
        marker.font.bold = True
        marker.font.color.rgb = _rgb(colors["accent"])
        _add_inline_runs(p, item, font_size, colors["text"])
    return tf


def _add_slide_header(slide, heading: str, colors: dict[str, str]) -> None:
    _add_text_box(
        slide,
        MARGIN_X,
        Inches(0.42),
        CONTENT_WIDTH,
        Inches(0.75),
        heading,
        26,
        colors["text"],
        bold=True,
        anchor=MSO_ANCHOR.MIDDLE,
    )
    _add_rect(slide, MARGIN_X, Inches(1.22), Inches(1.15), Inches(0.055), colors["accent"])
    _add_rect(
        slide,
        MARGIN_X + Inches(1.15),
        Inches(1.245),
        CONTENT_WIDTH - Inches(1.15),
        Inches(0.015),
        colors["border"],
    )


def _add_slide_number(slide, number: int, total: int, colors: dict[str, str]) -> None:
    _add_text_box(
        slide,
        Inches(11.65),
        Inches(6.95),
        Inches(0.95),
        Inches(0.32),
        f"{number} / {total}",
        10,
        colors["muted"],
        align=PP_ALIGN.RIGHT,
    )


def _set_cell_border(cell, color_hex: str, width_emu: str = "6350") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for edge in ("lnL", "lnR", "lnT", "lnB"):
        existing = tc_pr.find(qn(f"a:{edge}"))
        if existing is not None:
            tc_pr.remove(existing)
        ln = OxmlElement(f"a:{edge}")
        ln.set("w", width_emu)
        ln.set("cap", "flat")
        ln.set("cmpd", "sng")
        ln.set("algn", "ctr")
        solid = OxmlElement("a:solidFill")
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", color_hex.lstrip("#"))
        solid.append(srgb)
        ln.append(solid)
        tc_pr.append(ln)


def _render_hero(slide, s: dict[str, Any], colors: dict[str, str], *, is_title: bool) -> None:
    stripe_w = Inches(0.28 if is_title else 0.35)
    bar_top = Inches(2.15 if is_title else 2.8)
    bar_w = Inches(1.2 if is_title else 0.9)
    head_top = Inches(2.4 if is_title else 3.0)
    head_h = Inches(1.8 if is_title else 1.2)
    head_size = 40 if is_title else 36
    sub_top = Inches(4.35 if is_title else 4.3)
    sub_size = 20 if is_title else 18

    _add_rect(slide, Inches(0), Inches(0), stripe_w, SLIDE_HEIGHT, colors["accent"])
    _add_rect(slide, Inches(1.05), bar_top, bar_w, Inches(0.07), colors["accent"])
    _add_text_box(
        slide,
        Inches(1.05),
        head_top,
        Inches(10.8),
        head_h,
        s["heading"],
        head_size,
        colors["text"],
        bold=True,
        anchor=MSO_ANCHOR.BOTTOM if is_title else MSO_ANCHOR.MIDDLE,
    )
    if s.get("subtitle"):
        _add_text_box(
            slide,
            Inches(1.05),
            sub_top,
            Inches(10.0 if is_title else 9.8),
            Inches(1.1 if is_title else 1.0),
            s["subtitle"],
            sub_size,
            colors["muted"],
        )
    if is_title:
        _add_rect(slide, Inches(1.05), Inches(6.25), Inches(11.1), Inches(0.02), colors["border"])


def _render_title(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _render_hero(slide, s, colors, is_title=True)


def _render_section(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _render_hero(slide, s, colors, is_title=False)


def _render_bullets(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _add_slide_header(slide, s["heading"], colors)
    items = s.get("bullets") or ([s["subtitle"]] if s.get("subtitle") else [])
    _add_bullets_box(slide, MARGIN_X, Inches(1.65), CONTENT_WIDTH, Inches(5.0), items, colors)


def _render_two_column(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _add_slide_header(slide, s["heading"], colors)
    gap = Inches(0.4)
    col_w = (CONTENT_WIDTH - gap) / 2
    card_top = Inches(1.65)
    card_h = Inches(4.95)

    for idx, (title, bullets) in enumerate(
        (
            (s.get("left_title") or "Overview", s.get("left_bullets") or []),
            (s.get("right_title") or "Details", s.get("right_bullets") or []),
        )
    ):
        left = MARGIN_X + idx * (col_w + gap)
        _add_rect(slide, left, card_top, col_w, card_h, colors["surface"], border_hex=colors["border"], rounded=True)
        _add_rect(slide, left + Inches(0.35), card_top + Inches(0.32), Inches(0.65), Inches(0.055), colors["accent"])
        _add_text_box(
            slide,
            left + Inches(0.35),
            card_top + Inches(0.48),
            col_w - Inches(0.7),
            Inches(0.5),
            title,
            19,
            colors["text"],
            bold=True,
        )
        _add_bullets_box(
            slide,
            left + Inches(0.35),
            card_top + Inches(1.12),
            col_w - Inches(0.7),
            card_h - Inches(1.4),
            bullets,
            colors,
            font_size=15 if len(bullets) > 4 else 16,
            space_after_pt=10,
        )


def _fit_image_box(abs_path: str, max_w: float, max_h: float) -> tuple[float, float] | None:
    try:
        with Image.open(abs_path) as img:
            w, h = img.size
        if w <= 0 or h <= 0:
            return None
        scale = min(max_w / w, max_h / h)
        return (w * scale, h * scale)
    except Exception:
        return None


def _render_image_right(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    image_id = (s.get("image_id") or "").strip()
    abs_path = ""
    if image_id:
        record = view_image(image_id=image_id)
        abs_path = str((record or {}).get("abs_path") or "").strip()

    dims = _fit_image_box(abs_path, 5.4, 4.3) if abs_path else None
    if not abs_path or not dims:
        _render_bullets(slide, s, colors)
        return

    _add_slide_header(slide, s["heading"], colors)
    items = s.get("bullets") or ([s["subtitle"]] if s.get("subtitle") else [])
    _add_bullets_box(
        slide,
        MARGIN_X,
        Inches(1.75),
        Inches(5.75),
        Inches(4.8),
        items,
        colors,
        font_size=15 if len(items) > 4 else 16,
    )

    frame_left = Inches(6.95)
    frame_top = Inches(1.65)
    frame_w = Inches(5.63)
    frame_h = Inches(4.55)
    _add_rect(slide, frame_left, frame_top, frame_w, frame_h, colors["surface"], border_hex=colors["border"], rounded=True)

    pic_w, pic_h = dims
    pic_left = frame_left + (frame_w - Inches(pic_w)) / 2
    pic_top = frame_top + (frame_h - Inches(pic_h)) / 2
    try:
        slide.shapes.add_picture(abs_path, pic_left, pic_top, width=Inches(pic_w), height=Inches(pic_h))
    except Exception:
        _render_bullets(slide, s, colors)
        return

    if s.get("caption"):
        _add_text_box(
            slide,
            frame_left,
            frame_top + frame_h + Inches(0.1),
            frame_w,
            Inches(0.45),
            s["caption"],
            11,
            colors["muted"],
            italic=True,
            align=PP_ALIGN.CENTER,
        )


def _style_table_cell(
    cell,
    text: str,
    fill_hex: str,
    text_hex: str,
    border_hex: str,
    font_size: int,
    *,
    bold: bool = False,
    pad_y: float = 0.07,
) -> None:
    cell.fill.solid()
    cell.fill.fore_color.rgb = _rgb(fill_hex)
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left = cell.margin_right = Inches(0.14)
    cell.margin_top = cell.margin_bottom = Inches(pad_y)
    _set_cell_border(cell, border_hex)
    tf = cell.text_frame
    tf.word_wrap = True
    _add_inline_runs(tf.paragraphs[0], text, font_size, text_hex, base_bold=bold)


def _render_table(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _add_slide_header(slide, s["heading"], colors)
    tbl_data = s.get("table") or {}
    headers = tbl_data.get("headers") or []
    rows = tbl_data.get("rows") or []
    if not headers and not rows:
        _render_bullets(slide, s, colors)
        return

    col_count = max(len(headers), *(len(r) for r in rows)) if rows else len(headers)
    row_count = 1 + len(rows)
    est_h = min(Inches(4.9), Inches(0.62 * row_count))
    table = slide.shapes.add_table(row_count, col_count, MARGIN_X, Inches(1.68), CONTENT_WIDTH, est_h).table
    font_size = 13 if row_count > 5 or col_count > 4 else 14

    for c_idx in range(col_count):
        _style_table_cell(
            table.cell(0, c_idx),
            headers[c_idx] if c_idx < len(headers) else "",
            colors["accent"],
            colors["accent_text"],
            colors["border"],
            font_size,
            bold=True,
            pad_y=0.08,
        )
    for r_idx, row in enumerate(rows, start=1):
        row_fill = colors["surface"] if r_idx % 2 == 0 else colors["bg"]
        for c_idx in range(col_count):
            _style_table_cell(
                table.cell(r_idx, c_idx),
                row[c_idx] if c_idx < len(row) else "",
                row_fill,
                colors["text"],
                colors["border"],
                font_size,
            )


def _render_key_takeaways(slide, s: dict[str, Any], colors: dict[str, str]) -> None:
    _add_slide_header(slide, s["heading"], colors)
    items = (s.get("bullets") or [])[:6]
    if not items:
        return

    count = len(items)
    cols = 1 if count <= 3 else 2
    rows = (count + cols - 1) // cols
    gap_x = Inches(0.36) if cols > 1 else Inches(0)
    gap_y = Inches(0.28 if cols == 1 else 0.3)
    card_w = (CONTENT_WIDTH - gap_x * (cols - 1)) / cols
    max_card_h = Inches(1.38) if cols == 1 else Inches(4.95)
    card_h = min(max_card_h, (Inches(4.95) - gap_y * (rows - 1)) / rows)
    badge_sz = Inches(0.58 if cols == 1 else 0.5)

    for idx, text in enumerate(items):
        r, c = divmod(idx, cols)
        left = MARGIN_X + c * (card_w + gap_x)
        top = Inches(1.7) + r * (card_h + gap_y)
        _add_rect(slide, left, top, card_w, card_h, colors["surface"], border_hex=colors["border"], rounded=True)

        badge_top = top + (card_h - badge_sz) / 2 if cols == 1 else top + Inches(0.28)
        badge_left = left + Inches(0.32 if cols == 1 else 0.28)
        badge = _add_rect(slide, badge_left, badge_top, badge_sz, badge_sz, colors["accent"], rounded=True)
        btf = badge.text_frame
        btf.vertical_anchor = MSO_ANCHOR.MIDDLE
        bp = btf.paragraphs[0]
        bp.alignment = PP_ALIGN.CENTER
        _add_inline_runs(bp, str(idx + 1), 18 if cols == 1 else 16, colors["accent_text"], base_bold=True)

        if cols == 1:
            _add_text_box(
                slide,
                left + Inches(1.15),
                top + Inches(0.15),
                card_w - Inches(1.5),
                card_h - Inches(0.3),
                text,
                17,
                colors["text"],
                anchor=MSO_ANCHOR.MIDDLE,
            )
        else:
            _add_text_box(
                slide,
                left + Inches(0.28),
                top + Inches(0.9),
                card_w - Inches(0.56),
                card_h - Inches(1.1),
                text,
                15 if rows > 2 else 16,
                colors["text"],
            )


_LAYOUT_RENDERERS = {
    "title": _render_title,
    "section": _render_section,
    "bullets": _render_bullets,
    "two_column": _render_two_column,
    "image_right": _render_image_right,
    "table": _render_table,
    "key_takeaways": _render_key_takeaways,
}


def render_pptx_bytes(deck: dict[str, Any], theme: str = "clean_light") -> bytes:
    """Render a structured slide deck dictionary into 16:9 ``.pptx`` bytes."""
    norm_deck = _normalize_deck(deck if isinstance(deck, dict) else {})
    colors = _get_theme(theme)["colors"]

    prs = Presentation()
    prs.slide_width = SLIDE_WIDTH
    prs.slide_height = SLIDE_HEIGHT
    prs.core_properties.title = norm_deck["title"]
    blank_layout = prs.slide_layouts[6]

    slides = norm_deck["slides"]
    total = len(slides)

    for idx, slide_data in enumerate(slides, start=1):
        slide = prs.slides.add_slide(blank_layout)
        _set_slide_bg(slide, colors["bg"])
        layout = slide_data["layout"]
        _LAYOUT_RENDERERS.get(layout, _render_bullets)(slide, slide_data, colors)
        if layout != "title":
            _add_slide_number(slide, idx, total, colors)

        notes = slide_data.get("speaker_notes") or ""
        if notes:
            slide.notes_slide.notes_text_frame.text = notes

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()
