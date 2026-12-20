"""Tests for Slide Deck Generator capability (themes, JSON normalization, PPTX export, API)."""

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from app.capabilities import document_writer, slide_generator
from app.server import main as server_main

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFElEQVR4nGP8z8DAwMDAxMDAwMDAAQAI/wIBh5V6GQAAAABJRU5ErkJggg=="
)


class SlideGeneratorTest(unittest.TestCase):
    def test_list_themes(self):
        themes = slide_generator.list_themes()
        self.assertGreaterEqual(len(themes), 4)
        ids = {t["id"] for t in themes}
        self.assertTrue({"clean_light", "modern_dark", "corporate_blue", "warm_minimal"}.issubset(ids))
        required_keys = {"bg", "surface", "text", "muted", "accent", "border", "accent_text"}
        for theme in themes:
            self.assertEqual(set(theme["colors"].keys()), required_keys)
            for hex_val in theme["colors"].values():
                self.assertTrue(hex_val.startswith("#") and len(hex_val) == 7)

    def test_generate_slides_normalizes_and_validates_images(self):
        valid_id = "0123456789abcdef0123456789abcdef_report.pdf_p2"
        fake_images = [
            {
                "image_id": valid_id,
                "caption": "Revenue Chart",
                "file_name": "report.pdf",
                "path": "report.pdf",
                "url": f"/api/documents/image/{valid_id}",
            }
        ]
        # Intentionally omit opening title slide to verify automatic prepending,
        # and include one valid image_id and one invented image_id.
        llm_payload = {
            "title": "Q4 Earnings Review",
            "subtitle": "FY2026 Highlights",
            "slides": [
                {
                    "layout": "image_right",
                    "heading": "Revenue Trend",
                    "bullets": ["**Growth:** Up 22% YoY"],
                    "image_id": valid_id,
                    "caption": "Quarterly revenue",
                    "speaker_notes": "Walk through the Q4 spike.",
                },
                {
                    "layout": "image_right",
                    "heading": "Invalid Image Slide",
                    "bullets": ["Should clear unknown id"],
                    "image_id": "nonexistent_fake_id",
                    "speaker_notes": "",
                },
                {
                    "layout": "unknown_layout",
                    "heading": "Fallback Layout",
                    "bullets": ["Point A"],
                },
            ],
        }
        with (
            mock.patch.object(document_writer, "file_chunks", return_value=[{"text": "Revenue rose 22% in Q4."}]),
            mock.patch.object(slide_generator, "list_available_images", return_value=fake_images),
            mock.patch.object(
                slide_generator,
                "_generate",
                return_value=f"```json\n{json.dumps(llm_payload)}\n```",
            ) as mock_gen,
        ):
            res = slide_generator.generate_slides(
                scope="/tmp/docs",
                paths=["report.pdf"],
                instructions="Highlight revenue growth.",
                language="English",
                theme="modern_dark",
                slide_count=4,
                audience="Board",
                include_notes=True,
            )

        self.assertEqual(res["theme"], "modern_dark")
        self.assertEqual(res["sources_used"], ["report.pdf"])
        deck = res["deck"]
        self.assertEqual(deck["title"], "Q4 Earnings Review")
        self.assertEqual(len(deck["slides"]), 4)
        self.assertEqual(deck["slides"][0]["layout"], "title")
        self.assertEqual(deck["slides"][0]["heading"], "Q4 Earnings Review")
        self.assertEqual(deck["slides"][1]["image_id"], valid_id)
        self.assertEqual(deck["slides"][1]["image_url"], f"/api/documents/image/{valid_id}")
        self.assertEqual(deck["slides"][2]["image_id"], "")
        self.assertEqual(deck["slides"][2]["image_url"], "")
        self.assertEqual(deck["slides"][3]["layout"], "bullets")

        sent_prompt = mock_gen.call_args.args[0]
        self.assertIn(valid_id, sent_prompt)
        self.assertIn("Highlight revenue growth.", sent_prompt)

    def test_render_pptx_all_layouts_and_themes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = Path(tmpdir) / "chart.png"
            img_path.write_bytes(_TINY_PNG)
            valid_id = "abcdef0123456789abcdef0123456789_deck.pdf_p1"

            deck = {
                "title": "Annual Strategy Deck",
                "subtitle": "2027 Roadmap",
                "slides": [
                    {
                        "layout": "title",
                        "heading": "Annual Strategy Deck",
                        "subtitle": "2027 Roadmap",
                        "speaker_notes": "Welcome everyone.",
                    },
                    {
                        "layout": "section",
                        "heading": "Market Context",
                        "subtitle": "Key shifts over the past year",
                    },
                    {
                        "layout": "bullets",
                        "heading": "Core Priorities",
                        "bullets": [
                            "**Reliability:** 99.95% uptime SLA",
                            "**Speed:** Sub-200ms median search",
                        ],
                        "speaker_notes": "Emphasize SLA goal.",
                    },
                    {
                        "layout": "two_column",
                        "heading": "Strengths vs Risks",
                        "left_title": "Strengths",
                        "left_bullets": ["Strong retention", "Low churn"],
                        "right_title": "Risks",
                        "right_bullets": ["Rising compute cost", "Hiring pace"],
                    },
                    {
                        "layout": "image_right",
                        "heading": "Growth Curve",
                        "bullets": ["Steady quarter-over-quarter lift"],
                        "image_id": valid_id,
                        "caption": "Figure 1: Growth curve",
                    },
                    {
                        "layout": "table",
                        "heading": "KPI Summary",
                        "table": {
                            "headers": ["Metric", "Q3", "Q4"],
                            "rows": [
                                ["ARR", "$3.5M", "$4.2M"],
                                ["NRR", "112%", "118%"],
                            ],
                        },
                    },
                    {
                        "layout": "key_takeaways",
                        "heading": "Key Takeaways",
                        "bullets": [
                            "Invest in core platform reliability",
                            "Expand enterprise pilot program",
                            "Track gross margin monthly",
                        ],
                    },
                ],
            }

            with mock.patch.object(
                slide_generator,
                "view_image",
                return_value={"abs_path": str(img_path)},
            ):
                for theme_id in ("clean_light", "modern_dark"):
                    raw = slide_generator.render_pptx_bytes(deck, theme=theme_id)
                    self.assertGreater(len(raw), 1000)

                    prs = Presentation(io.BytesIO(raw))
                    self.assertEqual(len(prs.slides), 7)

                    # Cover slide text & speaker notes
                    s0_text = "\n".join(sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame)
                    self.assertIn("Annual Strategy Deck", s0_text)
                    self.assertIn("2027 Roadmap", s0_text)
                    self.assertEqual(prs.slides[0].notes_slide.notes_text_frame.text, "Welcome everyone.")

                    # Bullets slide strips **bold** markers cleanly
                    s2_text = "\n".join(sh.text_frame.text for sh in prs.slides[2].shapes if sh.has_text_frame)
                    self.assertIn("Reliability:", s2_text)
                    self.assertNotIn("**", s2_text)
                    self.assertEqual(prs.slides[2].notes_slide.notes_text_frame.text, "Emphasize SLA goal.")

                    # Embedded picture on image_right slide (index 4)
                    pics = [sh for sh in prs.slides[4].shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
                    self.assertEqual(len(pics), 1)
                    s4_text = "\n".join(sh.text_frame.text for sh in prs.slides[4].shapes if sh.has_text_frame)
                    self.assertIn("Figure 1: Growth curve", s4_text)

                    # Native table on table slide (index 5)
                    tables = [sh.table for sh in prs.slides[5].shapes if sh.has_table]
                    self.assertEqual(len(tables), 1)
                    tbl = tables[0]
                    self.assertEqual(len(tbl.rows), 3)
                    self.assertEqual(len(tbl.columns), 3)
                    self.assertEqual(tbl.cell(0, 0).text, "Metric")
                    self.assertEqual(tbl.cell(1, 2).text, "$4.2M")
                    self.assertEqual(tbl.cell(2, 2).text, "118%")

    def test_render_pptx_image_fallback(self):
        deck = {
            "title": "Fallback Deck",
            "slides": [
                {"layout": "title", "heading": "Fallback Deck", "subtitle": ""},
                {
                    "layout": "image_right",
                    "heading": "Missing Image Slide",
                    "bullets": ["Still renders cleanly"],
                    "image_id": "missing_id",
                    "caption": "Missing figure",
                },
            ],
        }
        with mock.patch.object(slide_generator, "view_image", return_value=None):
            raw = slide_generator.render_pptx_bytes(deck, theme="clean_light")

        prs = Presentation(io.BytesIO(raw))
        self.assertEqual(len(prs.slides), 2)
        s1_text = "\n".join(sh.text_frame.text for sh in prs.slides[1].shapes if sh.has_text_frame)
        self.assertIn("Missing Image Slide", s1_text)
        self.assertIn("Still renders cleanly", s1_text)
        pics = [sh for sh in prs.slides[1].shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
        self.assertEqual(len(pics), 0)

    def test_slides_api_routes(self):
        client = TestClient(server_main.app)
        resp = client.get("/api/slides/themes")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["themes"])

        export_resp = client.post(
            "/api/slides/export",
            json={
                "theme": "corporate_blue",
                "deck": {
                    "title": "Demo Deck",
                    "subtitle": "Overview",
                    "slides": [{"layout": "title", "heading": "Demo Deck", "subtitle": "Overview"}],
                },
            },
        )
        self.assertEqual(export_resp.status_code, 200)
        self.assertIn("presentationml.presentation", export_resp.headers["content-type"])
        self.assertIn('filename="demo-deck.pptx"', export_resp.headers["content-disposition"])
        prs = Presentation(io.BytesIO(export_resp.content))
        self.assertEqual(len(prs.slides), 1)


if __name__ == "__main__":
    unittest.main()
