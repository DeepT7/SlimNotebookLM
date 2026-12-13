"""Tests for the incremental indexing mechanisms (no Qdrant/LLM required).

Run with::

    python -m unittest discover -s tests -v
"""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app.indexing.content import ContentError, read_content
from app.indexing.metadata import MetadataCache
from app.indexing.scanner import file_meta, iter_files, scan_tree, snapshot
from app.indexing.watcher import FolderWatcher
from app.indexing.worker import UPSERT, BackgroundIndexer, Change
from app.ingestion import qdrant_index, sync
from app.retrieval.embedding_cache_store import EmbeddingCache


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ScannerTest(unittest.TestCase):
    def test_metadata_only_and_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "a.md", "# A")
            _write(root / "sub" / "b.txt", "b")
            _write(root / ".hidden.md", "hidden")
            _write(root / "sub" / "skip.bin", "bin")

            rels = sorted(meta.rel_path for meta in iter_files(root))
            self.assertEqual(rels, ["a.md", "sub/b.txt"])

            tree = scan_tree(root)
            self.assertEqual(tree["path"], "")
            names = sorted(child["name"] for child in tree["children"])
            self.assertEqual(names, ["a.md", "sub"])
            sub = next(child for child in tree["children"] if child["name"] == "sub")
            self.assertEqual(sub["children"][0]["path"], "sub/b.txt")

            meta = file_meta(root, "a.md")
            self.assertEqual(meta.size, 3)
            self.assertGreater(meta.mtime_ns, 0)
            self.assertIsNone(file_meta(root, "missing.md"))


class MetadataCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _write(self.root / "a.md", "one")
        self.cache = MetadataCache(self.root / "meta.sqlite3")
        self.scope = str(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_diff_lifecycle(self):
        files = snapshot(self.root)
        diff = self.cache.diff(self.scope, files, "v1")
        self.assertEqual(diff.added, ["a.md"])
        self.assertTrue(diff.changed)

        meta = files["a.md"]
        self.cache.mark_indexed(self.scope, meta, "hash-1", 2, "v1")
        diff = self.cache.diff(self.scope, files, "v1")
        self.assertEqual(diff.changed, [])
        self.assertEqual(diff.unchanged, 1)

        # Newer chunker version forces a re-index.
        self.assertEqual(self.cache.diff(self.scope, files, "v2").modified, ["a.md"])

        # Delete on disk is reported and can be removed from the cache.
        (self.root / "a.md").unlink()
        diff = self.cache.diff(self.scope, snapshot(self.root), "v1")
        self.assertEqual(diff.deleted, ["a.md"])
        self.cache.remove(self.scope, ["a.md"])
        self.assertEqual(self.cache.counts(self.scope)["total"], 0)

    def test_error_status_is_retried(self):
        meta = snapshot(self.root)["a.md"]
        self.cache.mark_error(self.scope, meta, "a.md", "boom", "v1")
        diff = self.cache.diff(self.scope, snapshot(self.root), "v1")
        self.assertEqual(diff.modified, ["a.md"])

    def test_failed_lists_error_rows_with_reason(self):
        meta = snapshot(self.root)["a.md"]
        self.cache.mark_error(self.scope, meta, "a.md", "PDF is password-protected", "v1")
        rows = self.cache.failed(self.scope)
        self.assertEqual([row["rel_path"] for row in rows], ["a.md"])
        self.assertEqual(rows[0]["error"], "PDF is password-protected")

        self.cache.mark_indexed(self.scope, meta, "hash-1", 1, "v1")
        self.assertEqual(self.cache.failed(self.scope), [])

    def test_touch_refresh(self):
        meta = snapshot(self.root)["a.md"]
        self.cache.mark_indexed(self.scope, meta, "hash-1", 2, "v1")
        time.sleep(0.01)
        (self.root / "a.md").touch()
        touched = snapshot(self.root)["a.md"]
        self.assertIn("a.md", self.cache.diff(self.scope, {**snapshot(self.root)}, "v1").modified)
        self.cache.mark_seen(self.scope, touched, "hash-1")
        self.assertEqual(
            self.cache.diff(self.scope, snapshot(self.root), "v1").changed, []
        )


class WorkerTest(unittest.TestCase):
    def test_batches_and_last_action_wins(self):
        batches = []
        worker = BackgroundIndexer(
            lambda scope, changes: batches.append((scope, changes)),
            debounce_seconds=0.2,
        )
        try:
            worker.submit("s", Change(UPSERT, "a.md"))
            worker.submit("s", Change(UPSERT, "b.md"))
            worker.submit("s", Change("delete", "b.md"))
            worker.submit("s", Change(UPSERT, "a.md"))
            self.assertTrue(worker.wait_idle(3))
        finally:
            worker.stop()
        self.assertEqual(len(batches), 1)
        scope, changes = batches[0]
        self.assertEqual(scope, "s")
        self.assertEqual(
            {(change.action, change.rel_path) for change in changes},
            {(UPSERT, "a.md"), ("delete", "b.md")},
        )


class ContentTest(unittest.TestCase):
    def test_reads_text_and_blocks_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "docs" / "a.md", "hello")
            payload = read_content(root, "docs/a.md")
            self.assertEqual(payload["text"], "hello")
            self.assertEqual(payload["path"], "docs/a.md")

            with self.assertRaises(ContentError):
                read_content(root, "../secret.txt")
            with self.assertRaises(ContentError):
                read_content(root, "missing.md")


class WatcherTest(unittest.TestCase):
    def test_polling_fallback_emits_upsert(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "a.md", "one")
            events = []
            watcher = FolderWatcher(
                lambda scope, change: events.append((change.action, change.rel_path)),
                debounce_seconds=0.05,
                poll_seconds=0.2,
            )
            watcher.start(str(root))
            try:
                time.sleep(0.4)
                _write(root / "new.md", "two")
                time.sleep(1.0)
            finally:
                watcher.stop()
            self.assertIn((UPSERT, "new.md"), events)


class ConcurrentEmbedChunksTest(unittest.TestCase):
    def test_parallel_batches_dedup_cache_and_upsert(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_db = Path(tmp) / "meta.sqlite3"
            cache = EmbeddingCache(cache_db)

            def make_chunk(cid: str, text: str) -> dict:
                return {
                    "chunk_id": cid,
                    "file_id": "file-1",
                    "root": tmp,
                    "path": "a.md",
                    "url": "file:///a.md",
                    "title": "A",
                    "section_heading": "Intro",
                    "section_id": "s1",
                    "doc_type": "md",
                    "char_count": len(text),
                    "text": text,
                }

            # 6 chunks, 5 unique texts (chunk-5 duplicates "t0").
            chunks = [
                make_chunk("c0", "t0"),
                make_chunk("c1", "t1"),
                make_chunk("c2", "t2"),
                make_chunk("c3", "t3"),
                make_chunk("c4", "t4"),
                make_chunk("c5", "t0"),
            ]

            lock = threading.Lock()
            active = 0
            max_active = 0
            batches_seen: list[list[str]] = []

            def fake_embed(texts: list[str]) -> list[list[float]]:
                nonlocal active, max_active
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                    batches_seen.append(list(texts))
                time.sleep(0.05)
                with lock:
                    active -= 1
                return [[float(len(t)), float(ord(t[-1]))] for t in texts]

            fake_client = mock.Mock()
            with mock.patch.object(qdrant_index, "BATCH_SIZE", 2), \
                 mock.patch.object(qdrant_index, "EMBED_MAX_WORKERS", 3), \
                 mock.patch.object(qdrant_index, "UPSERT_BATCH_SIZE", 4), \
                 mock.patch.object(qdrant_index, "CACHE_DB_PATH", cache_db), \
                 mock.patch.object(qdrant_index, "get_embedding_cache", lambda _p: cache), \
                 mock.patch.object(qdrant_index, "record_model", lambda: "test-model"), \
                 mock.patch.object(qdrant_index, "embed_texts", side_effect=fake_embed), \
                 mock.patch.object(qdrant_index, "get_client", lambda: fake_client):
                computed = qdrant_index._embed_chunks(chunks)

            self.assertEqual(computed, 5)
            self.assertGreaterEqual(max_active, 2)
            flat_embedded = [t for batch in batches_seen for t in batch]
            self.assertEqual(sorted(flat_embedded), ["t0", "t1", "t2", "t3", "t4"])

            cached = cache.get_many(["t0", "t1", "t2", "t3", "t4"], "test-model")
            self.assertEqual(len(cached), 5)

            upserted_points = [
                pt
                for call in fake_client.upsert.call_args_list
                for pt in call.kwargs["points"]
            ]
            self.assertEqual(len(upserted_points), 6)
            self.assertEqual(
                upserted_points[0].vector[qdrant_index.DENSE_VECTOR_NAME],
                upserted_points[5].vector[qdrant_index.DENSE_VECTOR_NAME],
            )


class ProgressiveSyncTest(unittest.TestCase):
    def test_sync_folder_orders_smallest_first_commits_per_file_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "large.md", "# Large\n\n" + ("word " * 200))
            _write(root / "small.md", "# Small\n\nhi")

            meta_cache = MetadataCache(root / "meta.sqlite3")
            fake_client = mock.Mock()
            fake_client.count.return_value = mock.Mock(count=0)

            committed_order: list[str] = []
            mark_calls: list[list[str]] = []
            progress_events: list[dict] = []

            def fake_commit(rel_path: str, file_chunks: list[dict]) -> int:
                committed_order.append(rel_path)
                return len(file_chunks)

            orig_mark = meta_cache.mark_indexed_many

            def spy_mark(scope: str, items):
                mark_calls.append([item[0].rel_path for item in items])
                return orig_mark(scope, items)

            meta_cache.mark_indexed_many = spy_mark  # type: ignore[method-assign]

            with mock.patch.object(sync, "get_client", lambda: fake_client), \
                 mock.patch.object(sync, "_ensure_collection", lambda *a, **k: False), \
                 mock.patch.object(sync, "_sync_outlines", lambda *a, **k: {"updated": 1, "deleted": 0}), \
                 mock.patch.object(sync, "_prune_cache_after_heal", lambda *a, **k: None), \
                 mock.patch("app.indexing.metadata.get_cache", lambda: meta_cache), \
                 mock.patch.object(qdrant_index, "get_client", lambda: fake_client), \
                 mock.patch.object(qdrant_index, "_ensure_collection", lambda *a, **k: False), \
                 mock.patch.object(qdrant_index, "PARSE_MAX_WORKERS", 1), \
                 mock.patch.object(qdrant_index, "commit_file_chunks", side_effect=fake_commit):
                stats = sync.sync_folder(
                    root,
                    auto_prune=False,
                    on_progress=lambda **kw: progress_events.append(kw),
                )

            # Smallest file is processed first, and each file commits individually.
            self.assertEqual(committed_order, ["small.md", "large.md"])
            self.assertEqual(mark_calls, [["small.md"], ["large.md"]])
            self.assertEqual(stats["changed"], 2)
            self.assertEqual(stats["failed"], {})
            self.assertEqual(progress_events[0], {"done": 0, "total": 2, "current": "", "indexed": 0, "failed": 0})
            self.assertEqual(progress_events[1]["done"], 1)
            self.assertEqual(progress_events[1]["current"], "small.md")
            self.assertEqual(progress_events[-1], {"done": 2, "total": 2, "current": "large.md", "indexed": 2, "failed": 0})

    def test_index_paths_detailed_parallel_spawn_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "a.md", "# A\n\nalpha content")
            _write(root / "b.md", "# B\n\nbeta content")

            fake_client = mock.Mock()
            indexed_callbacks: list[str] = []

            with mock.patch.object(qdrant_index, "get_client", lambda: fake_client), \
                 mock.patch.object(qdrant_index, "_ensure_collection", lambda *a, **k: False), \
                 mock.patch.object(qdrant_index, "PARSE_MAX_WORKERS", 2), \
                 mock.patch.object(qdrant_index, "commit_file_chunks", return_value=1) as mock_commit:
                chunks, computed, errors = qdrant_index.index_paths_detailed(
                    root,
                    ["a.md", "b.md"],
                    on_file_indexed=lambda rel, _c, _n: indexed_callbacks.append(rel),
                )

            self.assertEqual(errors, {})
            self.assertEqual(computed, 2)
            self.assertEqual(mock_commit.call_count, 2)
            self.assertEqual(sorted(indexed_callbacks), ["a.md", "b.md"])
            self.assertEqual(sorted({c["path"] for c in chunks}), ["a.md", "b.md"])


if __name__ == "__main__":
    unittest.main()
