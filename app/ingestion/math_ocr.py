"""Selective PDF math/formula OCR via configured Vision API models with SQLite cache."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

_MATH_FONT_TOKENS = (
    "cmmi", "cmsy", "cmex", "msam", "msbm", "cambriamath", "stix", "xits",
    "lmmath", "latinmodernmath", "eufm", "eurm", "txsy", "pxsy", "mt2",
    "mtex", "mtextra", "symbol", "mathematica", "mathjax", "katex", "euclid",
)

_MATH_SYMBOL_RE = re.compile(
    r"[\u2200-\u22FF\u2A00-\u2AFF\u27C0-\u27EF\U0001D400-\U0001D7FF\u0391-\u03C9]"
)
_GARBLED_RE = re.compile(r"[\uFFFD\uE000-\uF8FF]")
_EQUATION_LINE_RE = re.compile(
    r"(?:^|\s)(?:[A-Za-z0-9_()\[\]]+\s*[=<>≤≥≈≠±×÷]\s*[^\s]{1,})"
)
_OUTER_FENCE_RE = re.compile(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)

_MATH_OCR_PROMPT = (
    "Transcribe this PDF page verbatim into clean GitHub-Flavored Markdown.\n"
    "- Wrap inline math formulas in $...$ and standalone/display equations in $$...$$.\n"
    "- Preserve headings, lists, and Markdown tables accurately.\n"
    "- Omit running page headers and footers.\n"
    "- Output only the Markdown content with no outer code fence and no commentary."
)

_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_ocr_cache (
    file_hash   TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    model_key   TEXT NOT NULL,
    dpi         INTEGER NOT NULL,
    markdown    TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (file_hash, page_number, model_key, dpi)
)
"""


def _font_names(page: Any) -> list[str]:
    names: list[str] = []
    try:
        fonts = page.get_fonts() or []
    except Exception:
        return names
    for font in fonts:
        if isinstance(font, (list, tuple)) and len(font) >= 4 and font[3]:
            names.append(str(font[3]))
    return names


def _math_font_hits(font_names: list[str]) -> set[str]:
    hits: set[str] = set()
    for name in font_names:
        normalized = re.sub(r"[\s_\-+]", "", name.lower())
        for token in _MATH_FONT_TOKENS:
            if token in normalized:
                hits.add(token)
    return hits


def _equation_line_count(text: str) -> int:
    count = 0
    for raw in text.splitlines():
        line = raw.strip()
        if 3 <= len(line) <= 120 and _EQUATION_LINE_RE.search(line):
            count += 1
    return count


@dataclass(frozen=True)
class MathOcrThresholds:
    """Configurable per-page heuristic thresholds for ``pdf_math_ocr='auto'``."""

    min_math_fonts: int = 2
    min_equation_lines: int = 2
    min_math_symbols: int = 4
    min_garbled_chars: int = 3
    low_text_chars: int = 40
    min_drawings: int = 25


def load_thresholds() -> MathOcrThresholds:
    """Load heuristic thresholds lazily from ``settings.ingestion``."""
    try:
        from app.core.config import settings

        cfg = settings.ingestion
        return MathOcrThresholds(
            min_math_fonts=int(cfg.pdf_math_ocr_min_math_fonts),
            min_equation_lines=int(cfg.pdf_math_ocr_min_equation_lines),
            min_math_symbols=int(cfg.pdf_math_ocr_min_math_symbols),
            min_garbled_chars=int(cfg.pdf_math_ocr_min_garbled_chars),
            low_text_chars=int(cfg.pdf_math_ocr_low_text_chars),
            min_drawings=int(cfg.pdf_math_ocr_min_drawings),
        )
    except Exception:
        return MathOcrThresholds()


def page_needs_math_ocr(
    page: Any,
    extracted_text: str,
    *,
    thresholds: MathOcrThresholds | None = None,
) -> tuple[bool, str]:
    """Heuristically decide whether a PDF page needs Vision math OCR."""
    cfg = thresholds if thresholds is not None else load_thresholds()
    text = extracted_text or ""
    stripped = text.strip()

    # Heuristic 1: Dedicated math fonts present in the page dictionary.
    math_fonts = _math_font_hits(_font_names(page))
    math_symbols = len(_MATH_SYMBOL_RE.findall(text))
    if math_fonts and (
        len(math_fonts) >= cfg.min_math_fonts
        or math_symbols >= 1
        or _equation_line_count(text) >= cfg.min_equation_lines
    ):
        return True, "math_fonts"

    # Heuristic 2: Dense Unicode math/Greek symbols or garbled/PUA glyphs.
    garbled = len(_GARBLED_RE.findall(text))
    if garbled >= cfg.min_garbled_chars:
        return True, "garbled_glyphs"
    if math_symbols >= cfg.min_math_symbols:
        return True, "math_symbols"

    # Heuristic 3: Scanned or visual-only page (images/drawings with almost no text).
    if len(stripped) < cfg.low_text_chars:
        try:
            image_count = len(page.get_images() or [])
        except Exception:
            image_count = 0
        try:
            drawing_count = len(page.get_drawings() or [])
        except Exception:
            drawing_count = 0
        if image_count >= 1 or drawing_count >= cfg.min_drawings:
            return True, "low_text_visual"

    return False, ""


def _strip_markdown_fence(text: str) -> str:
    cleaned = (text or "").strip()
    match = _OUTER_FENCE_RE.match(cleaned)
    return match.group(1).strip() if match else cleaned


def _default_cache_path() -> Path:
    from app.core.config import INDEX_DIR

    return Path(INDEX_DIR) / "math_ocr_cache.sqlite3"


def _connect_cache(cache_path: Path) -> sqlite3.Connection:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(cache_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(_CACHE_SCHEMA)
    return conn


def get_cached_page(
    file_hash: str,
    page_number: int,
    model_key: str,
    dpi: int,
    *,
    cache_path: Path | None = None,
) -> str | None:
    """Return cached OCR Markdown for a page, or ``None`` on a cache miss."""
    path = cache_path if cache_path is not None else _default_cache_path()
    if not path.exists():
        return None
    conn = _connect_cache(path)
    try:
        row = conn.execute(
            "SELECT markdown FROM page_ocr_cache "
            "WHERE file_hash = ? AND page_number = ? AND model_key = ? AND dpi = ?",
            (file_hash, page_number, model_key, dpi),
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def put_cached_page(
    file_hash: str,
    page_number: int,
    model_key: str,
    dpi: int,
    markdown: str,
    *,
    cache_path: Path | None = None,
) -> None:
    """Store OCR Markdown for a PDF page in the SQLite cache."""
    path = cache_path if cache_path is not None else _default_cache_path()
    conn = _connect_cache(path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO page_ocr_cache "
            "(file_hash, page_number, model_key, dpi, markdown, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (file_hash, page_number, model_key, dpi, markdown, time.time()),
        )
        conn.commit()
    finally:
        conn.close()


def _file_sha256(path: Path) -> str:
    try:
        from app.ingestion.identity import file_hash

        return file_hash(path)
    except Exception:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()


def _vision_cache_key() -> str:
    try:
        from app.core.providers import get_role_models

        models = get_role_models("vision")
        if models:
            return ",".join(models)
    except Exception:
        pass
    try:
        from app.core.config import settings

        return ",".join(settings.images.vision_models) or "default"
    except Exception:
        return "default"


_FORMULA_ONLY_REASONS = frozenset({"math_fonts", "math_symbols", "garbled_glyphs"})


def _render_page_data_url(
    page: Any,
    dpi: int,
    *,
    grayscale: bool = False,
    jpeg_quality: int = 85,
    pymupdf_module: Any = None,
) -> str:
    """Render a PDF page to a data URL.

    Formula-only pages use grayscale JPEG to reduce payload size/latency, while
    visual or ``always`` pages retain full color PNG.
    """
    if grayscale:
        cs = getattr(pymupdf_module, "csGRAY", None)
        pixmap = (
            page.get_pixmap(dpi=dpi, colorspace=cs)
            if cs is not None
            else page.get_pixmap(dpi=dpi)
        )
        try:
            jpg_bytes = pixmap.tobytes("jpeg", jpg_quality=jpeg_quality)
            encoded = base64.b64encode(jpg_bytes).decode("ascii")
            return f"data:image/jpeg;base64,{encoded}"
        except (TypeError, ValueError):
            png_bytes = pixmap.tobytes("png")
            encoded = base64.b64encode(png_bytes).decode("ascii")
            return f"data:image/png;base64,{encoded}"

    pixmap = page.get_pixmap(dpi=dpi)
    png_bytes = pixmap.tobytes("png")
    encoded = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _resolve_jpeg_quality(jpeg_quality: int | None) -> int:
    if jpeg_quality is not None:
        return int(jpeg_quality)
    try:
        from app.core.config import settings

        return int(settings.ingestion.pdf_math_ocr_jpeg_quality)
    except Exception:
        return 85


def _resolve_settings(
    mode: str | None,
    dpi: int | None,
    max_workers: int | None,
    max_tokens: int | None,
) -> tuple[str, int, int, int]:
    if None not in (mode, dpi, max_workers, max_tokens):
        return str(mode).lower(), int(dpi), int(max_workers), int(max_tokens)
    try:
        from app.core.config import settings

        cfg = settings.ingestion
        return (
            str(mode if mode is not None else cfg.pdf_math_ocr).strip().lower(),
            int(dpi if dpi is not None else cfg.pdf_math_ocr_dpi),
            int(max_workers if max_workers is not None else cfg.pdf_math_ocr_max_workers),
            int(max_tokens if max_tokens is not None else cfg.pdf_math_ocr_max_tokens),
        )
    except Exception:
        return (
            str(mode or "auto").strip().lower(),
            int(dpi or 150),
            int(max_workers or 4),
            int(max_tokens or 2400),
        )


def ocr_pdf_pages(
    path: Path,
    pages: list[tuple[int, str]],
    *,
    mode: str | None = None,
    dpi: int | None = None,
    max_workers: int | None = None,
    max_tokens: int | None = None,
    cache_path: Path | None = None,
    describe_fn: Callable[..., str] | None = None,
    model_key: str | None = None,
    pymupdf_module: Any = None,
    thresholds: MathOcrThresholds | None = None,
    jpeg_quality: int | None = None,
) -> list[tuple[int, str]]:
    """Run selective Vision math OCR on PDF pages needing it, with graceful fallback."""
    eff_mode, eff_dpi, eff_workers, eff_max_tokens = _resolve_settings(
        mode, dpi, max_workers, max_tokens
    )
    eff_jpeg_quality = _resolve_jpeg_quality(jpeg_quality)
    if eff_mode == "off" or not pages:
        return pages

    if pymupdf_module is None:
        try:
            import pymupdf as pymupdf_module  # type: ignore[no-redef]
        except ImportError:
            return pages

    if describe_fn is None:
        from app.reasoning.generation import _describe_image

        describe_fn = _describe_image
        eff_model_key = model_key or _vision_cache_key()
    else:
        eff_model_key = model_key or "custom"

    digest = _file_sha256(path)
    eff_thresholds = thresholds if thresholds is not None else load_thresholds()
    results: dict[int, str] = {page_no: text for page_no, text in pages}
    to_render: list[tuple[int, str, str]] = []

    document = pymupdf_module.open(str(path))
    try:
        for page_no, text in pages:
            page_idx = page_no - 1
            if page_idx < 0 or page_idx >= document.page_count:
                continue
            page = document[page_idx]
            if eff_mode == "always":
                needed, reason = True, "always"
            else:
                needed, reason = page_needs_math_ocr(
                    page, text, thresholds=eff_thresholds
                )
            if not needed:
                continue

            cached = get_cached_page(
                digest, page_no, eff_model_key, eff_dpi, cache_path=cache_path
            )
            if cached is not None:
                results[page_no] = cached
                logger.debug("math_ocr cache hit: %s p.%d (%s)", path.name, page_no, reason)
                continue

            try:
                data_url = _render_page_data_url(
                    page,
                    eff_dpi,
                    grayscale=(reason in _FORMULA_ONLY_REASONS),
                    jpeg_quality=eff_jpeg_quality,
                    pymupdf_module=pymupdf_module,
                )
                to_render.append((page_no, data_url, reason))
            except Exception as error:
                logger.warning(
                    "math_ocr render failed for %s p.%d: %s", path.name, page_no, error
                )
    finally:
        document.close()

    if not to_render:
        return [(page_no, results[page_no]) for page_no, _ in pages]

    def _run_one(item: tuple[int, str, str]) -> tuple[int, str | None]:
        page_no, data_url, reason = item
        try:
            raw = describe_fn(data_url, _MATH_OCR_PROMPT, max_tokens=eff_max_tokens)
            cleaned = _strip_markdown_fence(raw)
            if cleaned:
                put_cached_page(
                    digest, page_no, eff_model_key, eff_dpi, cleaned, cache_path=cache_path
                )
                logger.info(
                    "math_ocr OCR'd %s p.%d (%s, %d chars)",
                    path.name, page_no, reason, len(cleaned),
                )
                return page_no, cleaned
        except Exception as error:
            logger.warning(
                "math_ocr fallback to extracted text for %s p.%d: %s",
                path.name, page_no, error,
            )
        return page_no, None

    workers = max(1, min(eff_workers, len(to_render)))
    if workers == 1:
        outcomes = [_run_one(item) for item in to_render]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(_run_one, to_render))

    for page_no, markdown in outcomes:
        if markdown:
            results[page_no] = markdown

    return [(page_no, results[page_no]) for page_no, _ in pages]
