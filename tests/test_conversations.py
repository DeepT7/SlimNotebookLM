"""Tests for conversation history titles, listing, and deletion.

Run with::

    python -m unittest tests.test_conversations -v
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import app_state
from app.server import main as server_main


class ConversationHistoryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self._tmp.name) / "app_state.json"
        self._patch = mock.patch.object(app_state, "STATE_PATH", self.state_path)
        self._patch.start()
        self.client = TestClient(server_main.app)

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_list_conversations_titles_truncation_and_ordering(self):
        c1 = app_state.new_conversation()
        c2 = app_state.new_conversation()
        app_state.append_turns(
            c1,
            [
                ("assistant", "Ignore assistant first"),
                ("user", "  First   question   about   retrieval  "),
                ("assistant", "Answer 1"),
            ],
        )
        long_prompt = "A" * 75
        app_state.append_turns(c2, [("user", long_prompt), ("assistant", "Answer 2")])

        items = app_state.list_conversations()
        by_id = {item["conversation_id"]: item for item in items}

        self.assertEqual(by_id[c1]["title"], "First question about retrieval")
        self.assertEqual(by_id[c1]["messages"], 3)
        self.assertEqual(by_id[c2]["title"], ("A" * 60) + "…")
        self.assertEqual(by_id[c2]["messages"], 2)
        self.assertEqual(by_id[app_state.DEFAULT_CONVERSATION]["title"], "New chat")

        # Most recently updated appears first.
        self.assertEqual(items[0]["conversation_id"], c2)

    def test_delete_conversation_and_http_endpoints(self):
        cid = app_state.new_conversation()
        app_state.append_turns(cid, [("user", "Hello DocIntel"), ("assistant", "Hi!")])

        listed = self.client.get("/api/conversations")
        self.assertEqual(listed.status_code, 200)
        matched = [c for c in listed.json() if c["conversation_id"] == cid]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["title"], "Hello DocIntel")

        deleted = self.client.delete(f"/api/conversation/{cid}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json(), {"deleted": True, "conversation_id": cid})

        # Second delete and unknown id return 404.
        self.assertEqual(self.client.delete(f"/api/conversation/{cid}").status_code, 404)
        self.assertFalse(app_state.delete_conversation("missing-id"))
        self.assertFalse(app_state.delete_conversation(""))

    def test_rename_and_pin_conversation_sorting_and_patch_endpoint(self):
        c1 = app_state.new_conversation()
        app_state.append_turns(c1, [("user", "Older question"), ("assistant", "Ans 1")])
        c2 = app_state.new_conversation()
        app_state.append_turns(c2, [("user", "Newer question"), ("assistant", "Ans 2")])

        # Pinning older c1 puts it ahead of newer c2.
        res = self.client.patch(
            f"/api/conversation/{c1}",
            json={"title": "  My   Custom   Title  ", "pinned": True},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["title"], "My Custom Title")
        self.assertTrue(body["pinned"])

        listed = self.client.get("/api/conversations").json()
        self.assertEqual(listed[0]["conversation_id"], c1)
        self.assertEqual(listed[0]["title"], "My Custom Title")
        self.assertTrue(listed[0]["pinned"])

        # Clearing custom title reverts to auto preview; unpinning restores recency sort.
        res2 = self.client.patch(
            f"/api/conversation/{c1}",
            json={"title": "", "pinned": False},
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["title"], "Older question")
        self.assertFalse(res2.json()["pinned"])

        listed2 = self.client.get("/api/conversations").json()
        self.assertEqual(listed2[0]["conversation_id"], c2)

        # Unknown conversation returns 404.
        self.assertEqual(
            self.client.patch("/api/conversation/missing-id", json={"pinned": True}).status_code,
            404,
        )
