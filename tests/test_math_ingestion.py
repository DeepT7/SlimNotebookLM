"""Unit tests for DOCX OMML->LaTeX, selective PDF math OCR, and $$...$$ protection."""

from __future__ import annotations

from io import BytesIO
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from app.ingestion.math_docx import (
    docx_has_omml,
    inject_docx_math_placeholders,
    omml_to_latex,
    restore_math_placeholders,
)
from app.ingestion.math_ocr import (
    MathOcrThresholds,
    get_cached_page,
    ocr_pdf_pages,
    page_needs_math_ocr,
    put_cached_page,
)

_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _parse_omml(snippet: str) -> ET.Element:
    return ET.fromstring(
        f'<m:oMath xmlns:m="{_M_NS}" xmlns:w="{_W_NS}">{snippet}</m:oMath>'
    )


def _write_docx(path: Path, body_xml: str) -> None:
    document_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}" xmlns:m="{_M_NS}">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("[Content_Types].xml", "<Types/>")


class _FakePixmap:
    def __init__(self, colorspace=None):
        self.colorspace = colorspace
        self.formats: list[tuple[str, int | None]] = []

    def tobytes(self, fmt: str = "png", jpg_quality: int | None = None) -> bytes:
        self.formats.append((fmt, jpg_quality))
        if fmt == "jpeg":
            return b"\xff\xd8\xff\xe0fakejpg"
        assert fmt == "png"
        return b"\x89PNG\r\n\x1a\nfake"


class _FakePage:
    def __init__(self, *, fonts=(), images=(), drawings=()):
        self._fonts = list(fonts)
        self._images = list(images)
        self._drawings = list(drawings)
        self.last_colorspace = "unset"
        self.last_pixmap: _FakePixmap | None = None

    def get_fonts(self):
        return self._fonts

    def get_images(self):
        return self._images

    def get_drawings(self):
        return self._drawings

    def get_pixmap(self, dpi=150, colorspace=None):
        self.last_colorspace = colorspace
        self.last_pixmap = _FakePixmap(colorspace=colorspace)
        return self.last_pixmap


class _FakeDocument:
    def __init__(self, pages):
        self._pages = list(pages)
        self.page_count = len(self._pages)
        self.closed = False

    def __getitem__(self, idx):
        return self._pages[idx]

    def close(self):
        self.closed = True


class _FakePyMuPDF:
    csGRAY = "GRAY"

    def __init__(self, pages):
        self._pages = pages
        self.last_doc: _FakeDocument | None = None

    def open(self, _path: str):
        self.last_doc = _FakeDocument(self._pages)
        return self.last_doc


class DocxOmmlLatexTest(unittest.TestCase):
    def test_fraction_and_linear_fraction(self):
        frac = _parse_omml(
            "<m:f><m:num><m:r><m:t>a+b</m:t></m:r></m:num>"
            "<m:den><m:r><m:t>c</m:t></m:r></m:den></m:f>"
        )
        self.assertEqual(omml_to_latex(frac), r"\frac{a+b}{c}")

        lin = _parse_omml(
            '<m:f><m:fPr><m:type m:val="lin"/></m:fPr>'
            "<m:num><m:r><m:t>x</m:t></m:r></m:num>"
            "<m:den><m:r><m:t>y</m:t></m:r></m:den></m:f>"
        )
        self.assertEqual(omml_to_latex(lin), "x / y")

    def test_radicals(self):
        sqrt = _parse_omml("<m:rad><m:e><m:r><m:t>x+1</m:t></m:r></m:e></m:rad>")
        self.assertEqual(omml_to_latex(sqrt), r"\sqrt{x+1}")

        nth = _parse_omml(
            "<m:rad><m:deg><m:r><m:t>3</m:t></m:r></m:deg>"
            "<m:e><m:r><m:t>x</m:t></m:r></m:e></m:rad>"
        )
        self.assertEqual(omml_to_latex(nth), r"\sqrt[3]{x}")

    def test_sub_sup_and_subsup(self):
        sup = _parse_omml(
            "<m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e>"
            "<m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>"
        )
        self.assertEqual(omml_to_latex(sup), "x^{2}")

        sub = _parse_omml(
            "<m:sSub><m:e><m:r><m:t>a</m:t></m:r></m:e>"
            "<m:sub><m:r><m:t>i</m:t></m:r></m:sub></m:sSub>"
        )
        self.assertEqual(omml_to_latex(sub), "a_{i}")

        subsup = _parse_omml(
            "<m:sSubSup><m:e><m:r><m:t>w</m:t></m:r></m:e>"
            "<m:sub><m:r><m:t>ij</m:t></m:r></m:sub>"
            "<m:sup><m:r><m:t>(l)</m:t></m:r></m:sup></m:sSubSup>"
        )
        self.assertEqual(omml_to_latex(subsup), "w_{ij}^{(l)}")

    def test_nary_sum_and_integral(self):
        summ = _parse_omml(
            '<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr>'
            "<m:sub><m:r><m:t>i=1</m:t></m:r></m:sub>"
            "<m:sup><m:r><m:t>n</m:t></m:r></m:sup>"
            "<m:e><m:r><m:t>x</m:t></m:r></m:e></m:nary>"
        )
        self.assertEqual(omml_to_latex(summ), r"\sum_{i=1}^{n} x")

        integ = _parse_omml(
            "<m:nary><m:naryPr/>"
            "<m:sub><m:r><m:t>0</m:t></m:r></m:sub>"
            "<m:sup><m:r><m:t>∞</m:t></m:r></m:sup>"
            "<m:e><m:r><m:t>f(t)dt</m:t></m:r></m:e></m:nary>"
        )
        self.assertEqual(omml_to_latex(integ), r"\int_{0}^{\infty} f(t)dt")

    def test_delimiters_matrix_accents_functions_and_greek(self):
        delim = _parse_omml(
            '<m:d><m:dPr><m:begChr m:val="{"/><m:endChr m:val="}"/></m:dPr>'
            "<m:e><m:r><m:t>α</m:t></m:r></m:e>"
            "<m:e><m:r><m:t>β</m:t></m:r></m:e></m:d>"
        )
        self.assertEqual(omml_to_latex(delim), r"\left\{\alpha , \beta\right\}")

        matrix = _parse_omml(
            "<m:m>"
            "<m:mr><m:e><m:r><m:t>1</m:t></m:r></m:e><m:e><m:r><m:t>2</m:t></m:r></m:e></m:mr>"
            "<m:mr><m:e><m:r><m:t>3</m:t></m:r></m:e><m:e><m:r><m:t>4</m:t></m:r></m:e></m:mr>"
            "</m:m>"
        )
        self.assertEqual(omml_to_latex(matrix), r"\begin{matrix} 1 & 2 \\ 3 & 4 \end{matrix}")

        acc = _parse_omml(
            '<m:acc><m:accPr><m:chr m:val="\u0302"/></m:accPr>'
            "<m:e><m:r><m:t>y</m:t></m:r></m:e></m:acc>"
        )
        self.assertEqual(omml_to_latex(acc), r"\hat{y}")

        func = _parse_omml(
            "<m:func><m:fName><m:r><m:t>sin</m:t></m:r></m:fName>"
            "<m:e><m:r><m:t>θ</m:t></m:r></m:e></m:func>"
        )
        self.assertEqual(omml_to_latex(func), r"\sin \theta")

        # Greek letter followed directly by ASCII letter must get a space separator.
        spaced = _parse_omml("<m:r><m:t>αx+β</m:t></m:r>")
        self.assertEqual(omml_to_latex(spaced), r"\alpha x+\beta")

    def test_inject_and_restore_docx_math_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            math_docx = Path(tmp) / "math.docx"
            body = (
                "<w:p><w:r><w:t>Inline: </w:t></w:r>"
                "<m:oMath><m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e>"
                "<m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup></m:oMath>"
                "<w:r><w:t> end.</w:t></w:r></w:p>"
                "<w:p><m:oMathPara><m:oMath>"
                "<m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>"
                "<m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>"
                "</m:oMath></m:oMathPara></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><m:oMath><m:r><m:t>α+β</m:t></m:r></m:oMath></w:p></w:tc></w:tr></w:tbl>"
            )
            _write_docx(math_docx, body)
            self.assertTrue(docx_has_omml(math_docx))

            injected = inject_docx_math_placeholders(math_docx)
            self.assertIsNotNone(injected)
            assert injected is not None
            modified_bytes, placeholders = injected
            self.assertEqual(len(placeholders), 3)

            with zipfile.ZipFile(BytesIO(modified_bytes), "r") as zf:
                # Other archive entries remain untouched.
                self.assertEqual(zf.read("[Content_Types].xml"), b"<Types/>")
                new_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertNotIn("oMath", new_xml)
                for token in placeholders:
                    self.assertIn(token, new_xml)

            tokens = list(placeholders.keys())
            simulated_md = f"Inline: {tokens[0]} end.\n\n{tokens[1]}\n\n| {tokens[2]} |"
            restored = restore_math_placeholders(simulated_md, placeholders)
            self.assertIn("Inline: $x^{2}$ end.", restored)
            self.assertIn("$$\n\\frac{1}{2}\n$$", restored)
            self.assertIn(r"| $\alpha+\beta$ |", restored)

            plain_docx = Path(tmp) / "plain.docx"
            _write_docx(plain_docx, "<w:p><w:r><w:t>Hello world</w:t></w:r></w:p>")
            self.assertFalse(docx_has_omml(plain_docx))
            self.assertIsNone(inject_docx_math_placeholders(plain_docx))


class PdfMathOcrTest(unittest.TestCase):
    def test_page_needs_math_ocr_heuristics(self):
        # Normal prose page -> False
        prose = _FakePage(fonts=[(1, "ttf", "Type1", "Helvetica")])
        needed, reason = page_needs_math_ocr(prose, "This is a regular prose paragraph. " * 5)
        self.assertFalse(needed)
        self.assertEqual(reason, "")

        # Math fonts -> True ("math_fonts")
        math_font_page = _FakePage(fonts=[(1, "t1", "Type1", "CMMI10"), (2, "t1", "Type1", "CMSY10")])
        needed, reason = page_needs_math_ocr(math_font_page, "x = y + z")
        self.assertTrue(needed)
        self.assertEqual(reason, "math_fonts")

        # Dense Unicode math symbols -> True ("math_symbols")
        needed, reason = page_needs_math_ocr(prose, "∑ ∫ ∂ α β ≤ ≥ ∈ ℝ")
        self.assertTrue(needed)
        self.assertEqual(reason, "math_symbols")

        # Garbled glyphs -> True ("garbled_glyphs")
        needed, reason = page_needs_math_ocr(prose, "Broken \uFFFD \uE001 \uFFFD glyphs")
        self.assertTrue(needed)
        self.assertEqual(reason, "garbled_glyphs")

        # Scanned/visual-only page -> True ("low_text_visual")
        scan_page = _FakePage(images=[(1, 0, 100, 100)])
        needed, reason = page_needs_math_ocr(scan_page, "Fig 1")
        self.assertTrue(needed)
        self.assertEqual(reason, "low_text_visual")

    def test_custom_thresholds_override_defaults(self):
        prose = _FakePage(fonts=[(1, "ttf", "Type1", "Helvetica")])
        # 5 math symbols triggers default threshold (4) but not strict threshold (10).
        sample = "∑ ∫ ∂ α β"
        self.assertTrue(page_needs_math_ocr(prose, sample)[0])
        strict = MathOcrThresholds(min_math_symbols=10)
        self.assertFalse(page_needs_math_ocr(prose, sample, thresholds=strict)[0])

        # 2 math fonts triggers default (2) but not min_math_fonts=3.
        font_page = _FakePage(fonts=[(1, "t1", "Type1", "CMMI10"), (2, "t1", "Type1", "CMSY10")])
        self.assertTrue(page_needs_math_ocr(font_page, "plain")[0])
        strict_fonts = MathOcrThresholds(min_math_fonts=3, min_equation_lines=5)
        self.assertFalse(page_needs_math_ocr(font_page, "plain", thresholds=strict_fonts)[0])

        # Drawings threshold honored.
        draw_page = _FakePage(drawings=[{}] * 12)
        self.assertFalse(page_needs_math_ocr(draw_page, "Fig")[0])
        loose_draw = MathOcrThresholds(min_drawings=10)
        self.assertEqual(
            page_needs_math_ocr(draw_page, "Fig", thresholds=loose_draw),
            (True, "low_text_visual"),
        )

    def test_sqlite_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "math_ocr_cache.sqlite3"
            self.assertIsNone(
                get_cached_page("abc123", 1, "model-a", 150, cache_path=cache_path)
            )
            put_cached_page("abc123", 1, "model-a", 150, "$$E = mc^2$$", cache_path=cache_path)
            self.assertEqual(
                get_cached_page("abc123", 1, "model-a", 150, cache_path=cache_path),
                "$$E = mc^2$$",
            )
            # Different dpi or model misses cache.
            self.assertIsNone(
                get_cached_page("abc123", 1, "model-a", 200, cache_path=cache_path)
            )
            self.assertIsNone(
                get_cached_page("abc123", 1, "model-b", 150, cache_path=cache_path)
            )

    def test_ocr_pdf_pages_selective_cache_off_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "book.pdf"
            pdf_path.write_bytes(b"%PDF-1.4 fake")
            cache_path = Path(tmp) / "cache.sqlite3"

            fake_pages = [
                _FakePage(fonts=[(1, "ttf", "Type1", "Helvetica")]),
                _FakePage(fonts=[(1, "t1", "Type1", "CMMI10"), (2, "t1", "Type1", "CMSY10")]),
            ]
            pages = [
                (1, "Plain introduction text that is long enough to avoid low-text detection."),
                (2, "garbled eq"),
            ]

            calls: list[str] = []

            def fake_describe(data_url: str, prompt: str, max_tokens: int | None = None) -> str:
                calls.append(data_url)
                return "```markdown\n$$\na^2 + b^2 = c^2\n$$\n```"

            fake_mupdf = _FakePyMuPDF(fake_pages)
            out = ocr_pdf_pages(
                pdf_path,
                pages,
                mode="auto",
                dpi=150,
                max_workers=2,
                max_tokens=1000,
                cache_path=cache_path,
                describe_fn=fake_describe,
                model_key="test-model",
                pymupdf_module=fake_mupdf,
                jpeg_quality=80,
            )
            self.assertEqual(len(calls), 1)  # Only page 2 OCR'd
            self.assertTrue(calls[0].startswith("data:image/jpeg;base64,"))
            self.assertEqual(fake_pages[1].last_colorspace, "GRAY")
            assert fake_pages[1].last_pixmap is not None
            self.assertEqual(fake_pages[1].last_pixmap.formats, [("jpeg", 80)])
            self.assertEqual(out[0][1], pages[0][1])
            self.assertEqual(out[1][1], "$$\na^2 + b^2 = c^2\n$$")
            assert fake_mupdf.last_doc is not None
            self.assertTrue(fake_mupdf.last_doc.closed)

            # Visual/low-text page keeps full color PNG.
            scan_page = _FakePage(images=[(1, 0, 100, 100)])
            scan_urls: list[str] = []

            def scan_describe(data_url: str, prompt: str, max_tokens: int | None = None) -> str:
                scan_urls.append(data_url)
                return "Chart caption"

            ocr_pdf_pages(
                pdf_path,
                [(1, "Fig")],
                mode="auto",
                dpi=150,
                max_workers=1,
                max_tokens=500,
                cache_path=Path(tmp) / "scan_cache.sqlite3",
                describe_fn=scan_describe,
                model_key="scan-model",
                pymupdf_module=_FakePyMuPDF([scan_page]),
            )
            self.assertTrue(scan_urls[0].startswith("data:image/png;base64,"))
            self.assertIsNone(scan_page.last_colorspace)

            # mode="always" also preserves color PNG.
            always_page = _FakePage(fonts=[(1, "t1", "Type1", "CMMI10"), (2, "t1", "Type1", "CMSY10")])
            always_urls: list[str] = []

            def always_describe(data_url: str, prompt: str, max_tokens: int | None = None) -> str:
                always_urls.append(data_url)
                return "Full page"

            ocr_pdf_pages(
                pdf_path,
                [(1, "eq")],
                mode="always",
                dpi=150,
                max_workers=1,
                max_tokens=500,
                cache_path=Path(tmp) / "always_cache.sqlite3",
                describe_fn=always_describe,
                model_key="always-model",
                pymupdf_module=_FakePyMuPDF([always_page]),
            )
            self.assertTrue(always_urls[0].startswith("data:image/png;base64,"))
            self.assertIsNone(always_page.last_colorspace)

            # Second run hits SQLite cache -> 0 API calls.
            out2 = ocr_pdf_pages(
                pdf_path,
                pages,
                mode="auto",
                dpi=150,
                max_workers=2,
                max_tokens=1000,
                cache_path=cache_path,
                describe_fn=fake_describe,
                model_key="test-model",
                pymupdf_module=_FakePyMuPDF(fake_pages),
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(out2[1][1], "$$\na^2 + b^2 = c^2\n$$")

            # mode="off" returns pages untouched with 0 API calls.
            out_off = ocr_pdf_pages(
                pdf_path,
                pages,
                mode="off",
                dpi=150,
                max_workers=2,
                max_tokens=1000,
                cache_path=cache_path,
                describe_fn=fake_describe,
                model_key="test-model",
                pymupdf_module=_FakePyMuPDF(fake_pages),
            )
            self.assertEqual(out_off, pages)

            # Fallback on Vision API error preserves original extracted text.
            def failing_describe(_url: str, _prompt: str, max_tokens: int | None = None) -> str:
                raise RuntimeError("API unavailable")

            out_err = ocr_pdf_pages(
                pdf_path,
                pages,
                mode="always",
                dpi=150,
                max_workers=1,
                max_tokens=1000,
                cache_path=Path(tmp) / "empty_cache.sqlite3",
                describe_fn=failing_describe,
                model_key="fail-model",
                pymupdf_module=_FakePyMuPDF(fake_pages),
            )
            self.assertEqual(out_err, pages)


class MathBlockProtectionTest(unittest.TestCase):
    def test_normalize_and_blocks_protect_display_math(self):
        try:
            from app.ingestion.extract import _blocks_from_markdown, _normalize_markdown
        except ImportError as exc:
            self.skipTest(f"extract dependencies unavailable: {exc}")

        sample = (
            "Intro\n\n"
            "$$\n"
            "# comment inside latex should not become heading\n"
            "f(x) = \\int_0^1 x^2 \\, dx <!-- keep -->\n"
            "$$\n\n"
            "Single line:\n\n"
            "$$E = mc^2$$\n"
        )
        normalized = _normalize_markdown(sample)
        self.assertIn("<!-- keep -->", normalized)

        blocks = _blocks_from_markdown(normalized)
        headings = [b for b in blocks if b["type"] == "heading"]
        self.assertEqual(headings, [])
        texts = [b["text"] for b in blocks if b["type"] == "text"]
        self.assertTrue(any("# comment inside latex" in t and t.endswith("$$") for t in texts))
        self.assertIn("$$E = mc^2$$", texts)

    def test_pack_units_keeps_long_display_math_intact(self):
        try:
            from app.ingestion.chunking import _pack_units
        except ImportError as exc:
            self.skipTest(f"chunking dependencies unavailable: {exc}")

        long_eq = "$$\n" + " + ".join(f"x_{i}" for i in range(60)) + "\n$$"
        parts = _pack_units([("Intro", 1), (long_eq, 1), ("After", 2)], target_chars=50, max_chars=80)
        self.assertEqual(parts[0], ("Intro", 1))
        self.assertEqual(parts[1], (long_eq, 1))
        self.assertEqual(parts[2], ("After", 2))

    def test_pack_units_keeps_display_math_with_lead_in(self):
        try:
            from app.ingestion.chunking import _pack_units
        except ImportError as exc:
            self.skipTest(f"chunking dependencies unavailable: {exc}")

        lead_in = "Consider the following equation for loss:"  # 41 chars
        eq = "$$\nL = x^2 + y^2\n$$"  # 18 chars -> combined 61 chars (> 50 target, <= 80 max)
        parts = _pack_units([(lead_in, 1), (eq, 1), ("Next paragraph.", 2)], target_chars=50, max_chars=80)
        self.assertEqual(parts[0], (f"{lead_in}\n\n{eq}", 1))
        self.assertEqual(parts[1], ("Next paragraph.", 2))


if __name__ == "__main__":
    unittest.main()
