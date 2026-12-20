"""Tests for prompt-configured document tasks (Transformation-as-data).

Run with::

    python -m unittest tests.test_tasks -v
"""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import jobs
from app.capabilities import tasks
from app.server import main as server_main, tasks_routes


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TaskRegistryAndExecutionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.docs_dir = self.tmp_root / "docs"
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self.doc_path = self.docs_dir / "paper.md"
        _write(self.doc_path, "# Intro\nAlpha 42.")

        self.user_tasks_dir = self.tmp_root / "user_tasks"
        self.results_dir = self.tmp_root / "task_results"

        self._patches = [
            mock.patch.object(tasks, "USER_TASKS_DIR", self.user_tasks_dir),
            mock.patch.object(tasks, "TASK_RESULTS_DIR", self.results_dir),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_builtin_tasks_loaded(self):
        all_tasks = tasks.list_tasks()
        ids = {t["id"] for t in all_tasks}
        self.assertEqual(ids, {"summary", "key_points", "study_qa", "critique", "glossary"})
        for item in all_tasks:
            self.assertEqual(item["source"], "builtin")
            self.assertFalse(item["overrides_builtin"])
            self.assertTrue(item["prompt_hash"])

    def test_validation_and_user_task_override_lifecycle(self):
        for bad_id in ("", "../bad", "bad id", "UPPER", "-lead"):
            with self.assertRaises(ValueError):
                tasks.validate_task_id(bad_id)
            self.assertIsNone(tasks.get_task(bad_id))

        with self.assertRaises(ValueError):
            tasks.save_user_task("valid_id", "   ", "prompt")
        with self.assertRaises(ValueError):
            tasks.save_user_task("valid_id", "Valid Name", "   ")

        created = tasks.save_user_task(
            task_id="custom_flashcards",
            name="Flashcards",
            prompt="Create flashcards for {title}.",
            description="Q/A cards",
        )
        self.assertEqual(created["source"], "user")
        self.assertFalse(created["overrides_builtin"])

        override = tasks.save_user_task(
            task_id="summary",
            name="Custom Summary",
            prompt="Custom summary prompt for {title}.",
        )
        self.assertEqual(override["source"], "user")
        self.assertTrue(override["overrides_builtin"])
        self.assertEqual(tasks.get_task("summary")["name"], "Custom Summary")

        # Deleting the user override restores the built-in template.
        self.assertTrue(tasks.delete_user_task("summary"))
        restored = tasks.get_task("summary")
        self.assertIsNotNone(restored)
        self.assertEqual(restored["source"], "builtin")
        self.assertFalse(tasks.delete_user_task("summary"))

    def test_run_task_single_pass_cache_and_invalidation(self):
        chunks = [{"chunk_id": "f:0", "text": "Chunk one about Alpha 42."}]
        with (
            mock.patch.object(tasks, "_file_chunks", return_value=chunks) as m_chunks,
            mock.patch.object(tasks, "_generate", return_value="Generated output") as m_gen,
        ):
            first = tasks.run_task(str(self.docs_dir), "paper.md", "key_points")
            self.assertFalse(first["cached"])
            self.assertEqual(first["output"], "Generated output")
            self.assertEqual(m_gen.call_count, 1)
            self.assertEqual(m_chunks.call_count, 1)

            # Second call hits cache with zero LLM/Qdrant calls.
            second = tasks.run_task(str(self.docs_dir), "paper.md", "key_points")
            self.assertTrue(second["cached"])
            self.assertEqual(second["output"], "Generated output")
            self.assertEqual(m_gen.call_count, 1)

            # Force bypasses cache.
            forced = tasks.run_task(str(self.docs_dir), "paper.md", "key_points", force=True)
            self.assertFalse(forced["cached"])
            self.assertEqual(m_gen.call_count, 2)

            # Prompt change invalidates cache.
            tasks.save_user_task(
                task_id="key_points",
                name="Key Points v2",
                prompt="Extract updated key points from {title}.",
            )
            stale_view = tasks.get_task_result(str(self.docs_dir), "paper.md", "key_points")
            self.assertIsNotNone(stale_view)
            self.assertTrue(stale_view["stale"])

            after_prompt_change = tasks.run_task(str(self.docs_dir), "paper.md", "key_points")
            self.assertFalse(after_prompt_change["cached"])
            self.assertEqual(m_gen.call_count, 3)

            # File content change invalidates cache.
            _write(self.doc_path, "# Intro\nAlpha 99 updated.")
            stale_list = tasks.list_task_results(str(self.docs_dir), "paper.md")
            self.assertEqual(len(stale_list), 1)
            self.assertTrue(stale_list[0]["stale"])

            after_file_change = tasks.run_task(str(self.docs_dir), "paper.md", "key_points")
            self.assertFalse(after_file_change["cached"])
            self.assertEqual(m_gen.call_count, 4)

            fresh_view = tasks.get_task_result(str(self.docs_dir), "paper.md", "key_points")
            self.assertFalse(fresh_view["stale"])

            # Removal helpers.
            self.assertEqual(tasks.remove_task_results(str(self.docs_dir), "paper.md", "key_points"), 1)
            self.assertEqual(tasks.remove_task_results(str(self.docs_dir), "paper.md", "key_points"), 0)

    def test_run_task_map_reduce_when_exceeding_budget(self):
        chunks = [
            {"chunk_id": "f:0", "text": "A" * 60},
            {"chunk_id": "f:1", "text": "B" * 60},
        ]
        calls = []

        def fake_generate(prompt, max_tokens=None):
            calls.append((prompt, max_tokens))
            if len(calls) <= 2:
                return f"partial-{len(calls)}"
            return "final-reduced"

        with (
            mock.patch.object(tasks, "_file_chunks", return_value=chunks),
            mock.patch.object(tasks, "_generate", side_effect=fake_generate),
            mock.patch.object(tasks, "prompt_char_budget", return_value=70),
        ):
            res = tasks.run_task(str(self.docs_dir), "paper.md", "summary")
            self.assertFalse(res["cached"])
            self.assertEqual(res["output"], "final-reduced")
            self.assertEqual(len(calls), 3)
            self.assertIn("partial-1", calls[2][0])
            self.assertIn("partial-2", calls[2][0])

    def test_run_task_error_cases(self):
        missing_task = tasks.run_task(str(self.docs_dir), "paper.md", "does_not_exist")
        self.assertEqual(missing_task["code"], "task_not_found")

        missing_file = tasks.run_task(str(self.docs_dir), "missing.md", "summary")
        self.assertEqual(missing_file["code"], "file_not_found")

        with mock.patch.object(tasks, "_file_chunks", return_value=[]):
            no_chunks = tasks.run_task(str(self.docs_dir), "paper.md", "summary")
            self.assertEqual(no_chunks["code"], "no_chunks")


class TaskApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.docs_dir = self.tmp_root / "docs"
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        _write(self.docs_dir / "note.md", "# Note\nHello world")

        self.user_tasks_dir = self.tmp_root / "user_tasks"
        self.results_dir = self.tmp_root / "task_results"

        self._patches = [
            mock.patch.object(tasks, "USER_TASKS_DIR", self.user_tasks_dir),
            mock.patch.object(tasks, "TASK_RESULTS_DIR", self.results_dir),
            mock.patch.object(tasks_routes, "resolve_scope", side_effect=lambda s: s or str(self.docs_dir)),
        ]
        for p in self._patches:
            p.start()
        self.client = TestClient(server_main.app)

    def tearDown(self):
        with jobs._lock:
            jobs._jobs.clear()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_crud_and_run_endpoints(self):
        # List built-ins
        resp = self.client.get("/api/tasks")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 5)

        # Detail
        detail = self.client.get("/api/tasks/summary")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], "summary")

        self.assertEqual(self.client.get("/api/tasks/nonexistent").status_code, 404)

        # Create custom user task
        created = self.client.post(
            "/api/tasks",
            json={
                "id": "action_items",
                "name": "Action Items",
                "description": "Extract action items",
                "prompt": "List action items in {title}.",
            },
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["source"], "user")

        bad = self.client.post(
            "/api/tasks",
            json={"id": "bad id!", "name": "Bad", "prompt": "x"},
        )
        self.assertEqual(bad.status_code, 400)

        # Run sync & check results endpoint
        with (
            mock.patch.object(tasks, "_file_chunks", return_value=[{"chunk_id": "n:0", "text": "Do X."}]),
            mock.patch.object(tasks, "_generate", return_value="- Do X"),
        ):
            run_resp = self.client.post(
                "/api/tasks/run",
                json={"task_id": "action_items", "path": "note.md"},
            )
            self.assertEqual(run_resp.status_code, 200)
            self.assertEqual(run_resp.json()["output"], "- Do X")

            all_res = self.client.get("/api/tasks/results", params={"path": "note.md"})
            self.assertEqual(all_res.status_code, 200)
            self.assertEqual(len(all_res.json()), 1)

            one_res = self.client.get(
                "/api/tasks/results",
                params={"path": "note.md", "task_id": "action_items"},
            )
            self.assertEqual(one_res.status_code, 200)
            self.assertFalse(one_res.json()["stale"])

            # Async run via job queue
            async_resp = self.client.post(
                "/api/tasks/run",
                json={"task_id": "summary", "path": "note.md", "async_run": True},
            )
            self.assertEqual(async_resp.status_code, 200)
            job_id = async_resp.json()["job_id"]
            deadline = time.time() + 3.0
            job_state = None
            while time.time() < deadline:
                job_state = self.client.get(f"/api/job/{job_id}").json()
                if job_state["status"] in ("done", "error"):
                    break
                time.sleep(0.01)
            self.assertIsNotNone(job_state)
            self.assertEqual(job_state["status"], "done")
            self.assertEqual(job_state["result"]["task_id"], "summary")

        # Delete user task
        deleted = self.client.delete("/api/tasks/action_items")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])
        self.assertEqual(self.client.delete("/api/tasks/action_items").status_code, 404)

        # Error mapping on missing task / missing file
        self.assertEqual(
            self.client.post("/api/tasks/run", json={"task_id": "unknown", "path": "note.md"}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/tasks/run", json={"task_id": "summary", "path": "missing.md"}).status_code,
            404,
        )
