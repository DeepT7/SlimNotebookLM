"""Tests for Document Writer capability (presets, brief autofill, generation, DOCX/MD export, API)."""

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from docx import Document
from fastapi.testclient import TestClient

from app.capabilities import document_writer
from app.server import main as server_main


class DocumentWriterUnitTest(unittest.TestCase):
    def test_presets_and_safe_filename(self):
        presets = document_writer.list_presets()
        ids = {p["id"] for p in presets}
        self.assertTrue({"report", "executive_summary", "proposal", "technical_spec", "memo", "custom"}.issubset(ids))
        self.assertEqual(document_writer.safe_filename("Q1 2026: Revenue & Risk!", "docx"), "q1-2026-revenue-risk.docx")
        self.assertEqual(document_writer.safe_filename("   ", ".md"), "document.md")

    def test_generate_document_passes_metadata_table_and_sources(self):
        chunks = [{"text": "Q1 revenue grew 18% YoY to $4.2M."}]
        with (
            mock.patch.object(document_writer, "file_chunks", return_value=chunks),
            mock.patch.object(
                document_writer,
                "_generate",
                return_value="```markdown\n## Executive Summary\nRevenue grew 18% [q1.pdf].\n```",
            ) as mock_gen,
        ):
            res = document_writer.generate_document(
                scope="/tmp/docs",
                paths=["q1.pdf"],
                metadata={
                    "doc_type": "executive_summary",
                    "title": "Q1 Board Brief",
                    "author": "Finance Team",
                    "date": "2026-12-16",
                    "audience": "Board of Directors",
                    "tone": "Crisp",
                    "sections": "Executive Summary, Risks",
                },
                custom_fields=[
                    {"key": "Decision Needed", "value": "Approve Q2 hiring budget"},
                    {"key": "", "value": ""},
                ],
                instructions="Keep under 1 page.",
            )

        self.assertEqual(res["title"], "Q1 Board Brief")
        self.assertEqual(res["sources_used"], ["q1.pdf"])
        self.assertEqual(res["markdown"], "## Executive Summary\nRevenue grew 18% [q1.pdf].")
        self.assertEqual(len(res["custom_fields"]), 1)

        sent_prompt = mock_gen.call_args.args[0]
        self.assertIn("Q1 Board Brief", sent_prompt)
        self.assertIn("Decision Needed | Approve Q2 hiring budget", sent_prompt)
        self.assertIn("Q1 revenue grew 18% YoY to $4.2M.", sent_prompt)
        self.assertIn("Keep under 1 page.", sent_prompt)

    def test_autofill_brief_parses_fenced_json_and_handles_empty_sources(self):
        empty = document_writer.autofill_brief("/tmp/docs", [], "report")
        self.assertIn("error", empty)

        payload = {
            "title": "Architecture Review",
            "language": "English",
            "audience": "Platform Engineers",
            "tone": "Technical",
            "sections": "Context, Design, Risks",
            "custom_fields": [{"key": "System / Component", "value": "Retriever"}],
        }
        with (
            mock.patch.object(document_writer, "file_chunks", return_value=[{"text": "Retriever design notes."}]),
            mock.patch.object(document_writer, "_generate", return_value=f"```json\n{json.dumps(payload)}\n```"),
        ):
            res = document_writer.autofill_brief("/tmp/docs", ["arch.md"], "technical_spec")

        self.assertEqual(res["title"], "Architecture Review")
        self.assertEqual(res["language"], "English")
        self.assertEqual(res["custom_fields"], [{"key": "System / Component", "value": "Retriever"}])
        self.assertEqual(res["sources_used"], ["arch.md"])

    def test_render_docx_bytes_and_markdown_export(self):
        meta = {
            "doc_type": "proposal",
            "title": "Cloud Migration Proposal",
            "author": "Alex",
            "date": "2026-12-16",
            "audience": "CTO",
            "tone": "Executive",
        }
        fields = [{"key": "Client", "value": "Acme Corp"}, {"key": "Budget", "value": "$50k"}]
        body = (
            "## Scope\n"
            "We will migrate **core services** with *zero downtime* and `blue-green` deploys.\n\n"
            "- Phase 1: Inventory\n"
            "1. Cutover\n\n"
            "| Phase | Cost |\n"
            "| --- | --- |\n"
            "| Discovery | $10k |\n"
            "| Execution | $40k |\n"
        )

        docx_bytes = document_writer.render_docx_bytes(body, meta, fields)
        loaded = Document(io.BytesIO(docx_bytes))
        self.assertEqual(loaded.core_properties.title, "Cloud Migration Proposal")
        self.assertEqual(loaded.core_properties.author, "Alex")

        all_para_text = "\n".join(p.text for p in loaded.paragraphs)
        self.assertIn("Cloud Migration Proposal", all_para_text)
        self.assertIn("Scope", all_para_text)
        self.assertIn("core services", all_para_text)
        self.assertIn("Phase 1: Inventory", all_para_text)

        # Two tables: cover metadata table + body markdown table
        self.assertEqual(len(loaded.tables), 2)
        meta_table_text = " | ".join(c.text for row in loaded.tables[0].rows for c in row.cells)
        self.assertIn("Acme Corp", meta_table_text)
        self.assertIn("$50k", meta_table_text)
        body_table_text = " | ".join(c.text for row in loaded.tables[1].rows for c in row.cells)
        self.assertIn("Discovery", body_table_text)
        self.assertIn("$40k", body_table_text)

        md_bytes = document_writer.render_markdown_export(body, meta, fields).decode("utf-8")
        self.assertIn("# Cloud Migration Proposal", md_bytes)
        self.assertIn("| Client | Acme Corp |", md_bytes)
        self.assertIn("## Scope", md_bytes)


class DocumentWriterApiTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server_main.app)

    def test_presets_generate_and_export_endpoints(self):
        resp = self.client.get("/api/documents/presets")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(any(p["id"] == "report" for p in resp.json()["presets"]))

        with (
            mock.patch("app.server.documents_routes.app_state.get_scope", return_value="/tmp/docs"),
            mock.patch.object(document_writer, "file_chunks", return_value=[{"text": "Alpha 123"}]),
            mock.patch.object(document_writer, "_generate", return_value="## Summary\nAlpha 123 [a.md]."),
        ):
            gen_resp = self.client.post(
                "/api/documents/generate",
                json={
                    "paths": ["a.md"],
                    "metadata": {"doc_type": "report", "title": "My Report", "author": "Ada"},
                    "custom_fields": [{"key": "Client", "value": "Beta"}],
                },
            )
        self.assertEqual(gen_resp.status_code, 200)
        self.assertEqual(gen_resp.json()["markdown"], "## Summary\nAlpha 123 [a.md].")

        exp_docx = self.client.post(
            "/api/documents/export",
            json={
                "format": "docx",
                "markdown": "## Edited Heading\nEdited body.",
                "metadata": {"doc_type": "report", "title": "My Report", "author": "Ada"},
                "custom_fields": [{"key": "Client", "value": "Beta"}],
            },
        )
        self.assertEqual(exp_docx.status_code, 200)
        self.assertIn("wordprocessingml.document", exp_docx.headers["content-type"])
        self.assertIn('filename="my-report.docx"', exp_docx.headers["content-disposition"])
        doc = Document(io.BytesIO(exp_docx.content))
        self.assertIn("Edited Heading", "\n".join(p.text for p in doc.paragraphs))

        exp_md = self.client.post(
            "/api/documents/export",
            json={
                "format": "md",
                "markdown": "## Edited Heading\nEdited body.",
                "metadata": {"doc_type": "report", "title": "My Report"},
                "custom_fields": [],
            },
        )
        self.assertEqual(exp_md.status_code, 200)
        self.assertIn("text/markdown", exp_md.headers["content-type"])
        self.assertIn("# My Report", exp_md.text)

    def test_none_chunk_text_and_runtime_error_surface_502(self):
        with (
            mock.patch.object(document_writer, "file_chunks", return_value=[{"text": None}, {"text": "Valid body"}]),
            mock.patch.object(document_writer, "_generate", return_value="## Ok\nValid body."),
        ):
            res = document_writer.generate_document("/tmp/docs", ["a.md"], {"title": "T"}, [])
        self.assertEqual(res["markdown"], "## Ok\nValid body.")

        with (
            mock.patch("app.server.documents_routes.app_state.get_scope", return_value="/tmp/docs"),
            mock.patch.object(document_writer, "file_chunks", return_value=[{"text": "Alpha"}]),
            mock.patch.object(document_writer, "_generate", side_effect=RuntimeError("API key missing")),
        ):
            err_resp = self.client.post(
                "/api/documents/generate",
                json={"paths": ["a.md"], "metadata": {"title": "T"}},
            )
        self.assertEqual(err_resp.status_code, 502)
        self.assertEqual(err_resp.json()["detail"], "API key missing")

    def test_indexed_images_prompt_docx_embed_and_endpoint(self):
        # Minimal valid 1x1 transparent PNG
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        )
        image_id = "0123456789abcdef0123456789abcdef_s1_p0"
        with tempfile.TemporaryDirectory() as tmp:
            png_path = Path(tmp) / "chart.png"
            png_path.write_bytes(png_bytes)

            with (
                mock.patch.object(
                    document_writer,
                    "available_images",
                    return_value=[
                        {"image_id": image_id, "caption": "Chart 1", "file_name": "report.pdf", "path": "report.pdf"}
                    ],
                ),
                mock.patch.object(
                    document_writer,
                    "view_image",
                    return_value={"abs_path": str(png_path), "caption": "Chart 1"},
                ),
            ):
                with (
                    mock.patch.object(document_writer, "file_chunks", return_value=[{"text": "Revenue chart data."}]),
                    mock.patch.object(
                        document_writer,
                        "_generate",
                        return_value=f"## Visual\n\n![Chart 1](/api/documents/image/{image_id})",
                    ) as mock_gen,
                ):
                    res = document_writer.generate_document("/tmp/docs", ["report.pdf"], {"title": "Img Doc"}, [])
                self.assertIn("Available Source Images", mock_gen.call_args.args[0])
                self.assertIn(image_id, mock_gen.call_args.args[0])
                self.assertEqual(len(res["available_images"]), 1)

                docx_bytes = document_writer.render_docx_bytes(res["markdown"], {"title": "Img Doc"}, [])
                loaded = Document(io.BytesIO(docx_bytes))
                self.assertEqual(len(loaded.inline_shapes), 1)
                self.assertIn("Chart 1", "\n".join(p.text for p in loaded.paragraphs))

            with mock.patch("app.server.documents_routes.view_image", return_value={"abs_path": str(png_path)}):
                ok_img = self.client.get(f"/api/documents/image/{image_id}")
            self.assertEqual(ok_img.status_code, 200)
            self.assertEqual(ok_img.content, png_bytes)

            with mock.patch("app.server.documents_routes.view_image", return_value=None):
                missing_img = self.client.get("/api/documents/image/bad_id")
            self.assertEqual(missing_img.status_code, 404)
