"""Tests for the side-by-side document viewer routes and static assets."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.server import files_routes, main as server_main, office_pdf

client = TestClient(server_main.app)


class ViewerRoutesTest(unittest.TestCase):
    def test_file_raw_serves_pdf_inline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
            (tmp_path / "sample.pdf").write_bytes(pdf_bytes)

            with patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)):
                resp = client.get("/api/file/raw", params={"path": "sample.pdf"})

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.headers["content-type"].startswith("application/pdf"))
        self.assertIn("inline", resp.headers.get("content-disposition", ""))
        self.assertEqual(resp.content, pdf_bytes)

    def test_file_raw_rejects_traversal_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)):
                traversal = client.get("/api/file/raw", params={"path": "../secret.pdf"})
                missing = client.get("/api/file/raw", params={"path": "does-not-exist.pdf"})

        self.assertEqual(traversal.status_code, 400)
        self.assertEqual(missing.status_code, 404)

    def test_file_preview_pdf_markdown_text_and_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            (tmp_path / "notes.md").write_text("# Hello\n\nWorld\n", encoding="utf-8")
            (tmp_path / "plain.txt").write_text("just plain text", encoding="utf-8")
            (tmp_path / "report.docx").write_bytes(b"PK\x03\x04\x00\x00binary")
            (tmp_path / "unknown.bin").write_bytes(b"\x00\x01\x02\x03\xff\xfe")

            mock_chunks = [
                {"section_title_clean": "Overview", "text": "First paragraph."},
                {"section_title_clean": "Overview", "text": "Second paragraph."},
                {"section_title_clean": "Details", "text": "More details."},
            ]

            def fake_file_chunks(_root: str, rel_path: str):
                return mock_chunks if rel_path == "report.docx" else []

            with (
                patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)),
                patch.object(files_routes, "cap_file_chunks", side_effect=fake_file_chunks),
                patch.object(files_routes, "can_convert_office", return_value=False),
            ):
                pdf_resp = client.get("/api/file/preview", params={"path": "doc.pdf"})
                md_resp = client.get("/api/file/preview", params={"path": "notes.md"})
                txt_resp = client.get("/api/file/preview", params={"path": "plain.txt"})
                docx_resp = client.get("/api/file/preview", params={"path": "report.docx"})
                bin_resp = client.get("/api/file/preview", params={"path": "unknown.bin"})

        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.json()["kind"], "pdf")
        self.assertEqual(pdf_resp.json()["pdf_url"], "/api/file/raw?path=doc.pdf")

        self.assertEqual(md_resp.status_code, 200)
        self.assertEqual(md_resp.json()["kind"], "markdown")
        self.assertIn("# Hello", md_resp.json()["text"])

        self.assertEqual(txt_resp.status_code, 200)
        self.assertEqual(txt_resp.json()["kind"], "text")
        self.assertEqual(txt_resp.json()["text"], "just plain text")

        self.assertEqual(docx_resp.status_code, 200)
        docx_data = docx_resp.json()
        self.assertEqual(docx_data["kind"], "markdown")
        self.assertTrue(docx_data["from_index"])
        self.assertTrue(docx_data["libreoffice_missing"])
        self.assertIn("## Overview", docx_data["text"])
        self.assertIn("First paragraph.", docx_data["text"])
        self.assertIn("## Details", docx_data["text"])

        self.assertEqual(bin_resp.status_code, 200)
        self.assertEqual(bin_resp.json()["kind"], "unsupported")

    def test_file_preview_office_uses_pdf_when_libreoffice_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "my report.docx").write_bytes(b"PK\x03\x04binary")

            with (
                patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)),
                patch.object(files_routes, "can_convert_office", return_value=True),
            ):
                resp = client.get("/api/file/preview", params={"path": "my report.docx"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["kind"], "pdf")
        self.assertTrue(data["converted"])
        self.assertEqual(data["pdf_url"], "/api/file/raw?path=my%20report.docx&as_pdf=1")

    def test_file_pdf_endpoint_serves_converted_and_handles_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "report.docx").write_bytes(b"PK\x03\x04binary")
            (tmp_path / "plain.txt").write_text("hello", encoding="utf-8")
            fake_pdf = tmp_path / "converted.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\nconverted\n%%EOF\n")

            with (
                patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)),
                patch.object(files_routes, "convert_to_pdf", return_value=fake_pdf),
            ):
                ok_resp = client.get("/api/file/raw", params={"path": "report.docx", "as_pdf": "1"})
                bad_ext = client.get("/api/file/raw", params={"path": "plain.txt", "as_pdf": "1"})

            with (
                patch.object(files_routes, "resolve_scope", return_value=str(tmp_path)),
                patch.object(
                    files_routes,
                    "convert_to_pdf",
                    side_effect=office_pdf.OfficeConversionError(
                        "LibreOffice (soffice) is not installed on the server"
                    ),
                ),
            ):
                missing_lo = client.get("/api/file/raw", params={"path": "report.docx", "as_pdf": "1"})

        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.headers["content-type"].startswith("application/pdf"))
        self.assertIn("inline", ok_resp.headers.get("content-disposition", ""))
        self.assertEqual(ok_resp.content, b"%PDF-1.4\nconverted\n%%EOF\n")
        self.assertEqual(bad_ext.status_code, 400)
        self.assertEqual(missing_lo.status_code, 503)

    def test_office_pdf_convert_caches_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            source = tmp_path / "deck.pptx"
            source.write_bytes(b"PK\x03\x04pptx")
            cache_dir = tmp_path / "cache"

            def fake_run(cmd, **_kwargs):
                out_idx = cmd.index("--outdir") + 1
                out_dir = Path(cmd[out_idx])
                (out_dir / "deck.pdf").write_bytes(b"%PDF-1.4\ndeck\n%%EOF\n")
                res = MagicMock()
                res.returncode = 0
                res.stderr = ""
                res.stdout = ""
                return res

            with (
                patch.object(office_pdf, "PDF_CACHE_DIR", cache_dir),
                patch.object(office_pdf, "find_libreoffice", return_value="/usr/bin/soffice"),
                patch.object(office_pdf.subprocess, "run", side_effect=fake_run) as m_run,
            ):
                first = office_pdf.convert_to_pdf(source)
                second = office_pdf.convert_to_pdf(source)

            self.assertEqual(first, second)
            self.assertTrue(first.is_file())
            self.assertEqual(first.read_bytes(), b"%PDF-1.4\ndeck\n%%EOF\n")
            self.assertEqual(m_run.call_count, 1)

    def test_static_viewer_assets_have_js_mime_type(self):
        viewer_resp = client.get("/static/viewer_ui.js")
        self.assertEqual(viewer_resp.status_code, 200)
        self.assertIn("javascript", viewer_resp.headers.get("content-type", ""))

        pdfjs_path = server_main.STATIC_DIR / "vendor" / "pdfjs" / "pdf.min.mjs"
        if pdfjs_path.exists():
            pdfjs_resp = client.get("/static/vendor/pdfjs/pdf.min.mjs")
            self.assertEqual(pdfjs_resp.status_code, 200)
            self.assertIn("javascript", pdfjs_resp.headers.get("content-type", ""))


if __name__ == "__main__":
    unittest.main()
