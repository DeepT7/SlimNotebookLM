"""Unit tests for the bounded in-memory background job registry."""

import threading
import time
import unittest
from unittest import mock

from app import jobs


class JobRetentionTest(unittest.TestCase):
    def setUp(self):
        with jobs._lock:
            jobs._jobs.clear()

    def tearDown(self):
        with jobs._lock:
            jobs._jobs.clear()

    def test_prunes_oldest_finished_jobs_past_limit(self):
        with mock.patch.object(jobs, "MAX_JOBS", 3):
            ids = []
            for i in range(5):
                jid = jobs.submit(f"job:{i}", lambda x=i: x)
                ids.append(jid)
                # Wait for completion so finished_at ordering is deterministic.
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if (jobs.get(jid) or {}).get("status") == "done":
                        break
                    time.sleep(0.005)

            kept = jobs.list_jobs()
            self.assertEqual(len(kept), 3)
            kept_ids = {j["id"] for j in kept}
            self.assertEqual(kept_ids, set(ids[2:]))

    def test_never_prunes_running_jobs(self):
        started = threading.Event()
        release = threading.Event()

        def slow():
            started.set()
            release.wait(timeout=2.0)
            return "ok"

        with mock.patch.object(jobs, "MAX_JOBS", 2):
            running_id = jobs.submit("slow", slow)
            self.assertTrue(started.wait(timeout=2.0))

            done_ids = []
            for i in range(3):
                jid = jobs.submit(f"fast:{i}", lambda x=i: x)
                done_ids.append(jid)
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if (jobs.get(jid) or {}).get("status") == "done":
                        break
                    time.sleep(0.005)

            # Running job is preserved; only the oldest finished jobs are evicted.
            self.assertIsNotNone(jobs.get(running_id))
            self.assertEqual((jobs.get(running_id) or {}).get("status"), "running")
            self.assertEqual(len(jobs.list_jobs()), 2)
            self.assertIsNone(jobs.get(done_ids[0]))
            self.assertIsNone(jobs.get(done_ids[1]))
            self.assertIsNotNone(jobs.get(done_ids[2]))

            release.set()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if (jobs.get(running_id) or {}).get("status") == "done":
                    break
                time.sleep(0.005)

    def test_submit_with_progress_exposes_snapshot(self):
        halfway = threading.Event()
        proceed = threading.Event()

        def worker(on_progress):
            on_progress(done=1, total=2, current="a.md")
            halfway.set()
            proceed.wait(timeout=2.0)
            on_progress(done=2, total=2, current="b.md")
            return {"ok": True}

        jid = jobs.submit_with_progress("sync:test", worker)
        self.assertTrue(halfway.wait(timeout=2.0))

        snap = jobs.get(jid)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["progress"], {"done": 1, "total": 2, "current": "a.md"})
        snap["progress"]["done"] = 999  # caller mutation must not leak into registry
        self.assertEqual(jobs.get(jid)["progress"]["done"], 1)

        proceed.set()
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if (jobs.get(jid) or {}).get("status") == "done":
                break
            time.sleep(0.005)

        final = jobs.get(jid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["progress"], {"done": 2, "total": 2, "current": "b.md"})
        self.assertEqual(final["result"], {"ok": True})


if __name__ == "__main__":
    unittest.main()
