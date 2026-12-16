"""Incremental folder sync: metadata diff -> re-index only what changed."""

import json
import logging
from pathlib import Path
import threading
from typing import Callable

from qdrant_client import models

from app.core.config import (
    CACHE_PRUNE_MIN_EXTRA,
    CACHE_PRUNE_RATIO,
    DOCS_DIR,
    INDEX_VERSION,
)
from app.core.scope import normalize_root
from app.ingestion.identity import file_hash
from app.ingestion.qdrant_index import (
    INDEX_LOCK,
    _ensure_collection,
    cache_line_count,
    index_paths_detailed,
    prune_cache,
    remove_paths,
)
from app.retrieval.store import active_collection_name, collection_exists, get_client

logger = logging.getLogger(__name__)
_SYNC_LOCK = threading.RLock()


def _resolve_root(root: Path) -> Path:
    """Never create an arbitrary folder from a mistyped path (only DOCS_DIR)."""
    root = Path(root)
    if not root.is_dir():
        if root == Path(DOCS_DIR):
            root.mkdir(parents=True, exist_ok=True)
        else:
            raise FileNotFoundError(f"Folder not found: {root.as_posix()}")
    return root


def _classify_changes(
    cache, scope: str, cached: dict, files: dict, diff, *, force: bool = False
) -> tuple[dict[str, str], list[str]]:
    """Hash files that mtime/size flagged; keep only real content changes."""
    hashes: dict[str, str] = {}
    changed: list[str] = []
    for rel_path in diff.changed:
        meta = files[rel_path]
        digest = file_hash(Path(meta.abs_path))
        hashes[rel_path] = digest
        row = cached.get(rel_path)
        if (
            not force
            and row
            and row.get("content_hash") == digest
            and row.get("status") == "indexed"
            and row.get("index_version") == INDEX_VERSION
        ):
            cache.mark_seen(scope, meta, digest)
            continue
        changed.append(rel_path)
    return hashes, changed


def _group_by_path(chunks: list[dict]) -> dict[str, list[dict]]:
    chunks_by_path: dict[str, list[dict]] = {}
    for chunk in chunks:
        chunks_by_path.setdefault(chunk["path"], []).append(chunk)
    return chunks_by_path


def _sync_outlines(root: Path, hashes: dict, chunks_by_path: dict, deleted: list[str]) -> dict:
    """Refresh each Document Card's outline tree; never let cards break indexing."""
    try:
        from app.capabilities.registry import sync_outlines

        return sync_outlines(root, hashes, chunks_by_path, deleted)
    except Exception as error:
        logger.warning("could not update document outlines: %s", error)
        return {"updated": 0, "deleted": 0, "error": str(error)}


def _remove_insights(root: Path, deleted: list[str]) -> None:
    """Drop cached task results of documents removed from the folder."""
    try:
        from app.capabilities.tasks import remove_task_results

        for rel_path in deleted:
            remove_task_results(str(root), rel_path)
    except Exception as error:
        logger.warning("could not remove cached insights: %s", error)


def _prune_cache_after_heal(client, stats: dict) -> None:
    """Threshold-based cache cleanup, skipped when a heal wrote nothing.

    Pruning after an incomplete self-heal would delete the vectors the heal needs.
    """
    if stats.get("self_healed") and not stats.get("chunks_reindexed"):
        stats["cache_prune_skipped"] = "self_heal_incomplete"
        return
    collection = active_collection_name()
    live_count = (
        client.count(collection_name=collection).count
        if collection_exists(client, collection)
        else 0
    )
    cached_count = cache_line_count()
    if cached_count > live_count * CACHE_PRUNE_RATIO + CACHE_PRUNE_MIN_EXTRA:
        stats["cache_pruned"] = prune_cache()["removed"]


def _self_heal_reason(
    client,
    rows: dict,
    changed: list[str],
    scope: str | None = None,
) -> str | None:
    """Why a "nothing changed" diff actually lost vectors, or None."""
    if not changed:
        cache_looks_indexed = False
        expected_points = 0
        stale_files: list[str] = []
        for rel_path, row in rows.items():
            if row.get("status") != "indexed":
                continue
            cache_looks_indexed = True
            expected_points += int(row.get("chunk_count") or 0)
            stale_files.append(rel_path)
        if not cache_looks_indexed:
            return None
    else:
        # Pending changes exist; still count the store to catch partial data loss.
        expected_points = sum(
            int(row.get("chunk_count") or 0)
            for row in rows.values()
            if row.get("status") == "indexed"
        )

    count_filter = (
        models.Filter(
            must=[models.FieldCondition(key="root", match=models.MatchValue(value=scope))]
        )
        if scope
        else None
    )
    collection = active_collection_name()
    if collection_exists(client, collection):
        live = client.count(
            collection_name=collection,
            count_filter=count_filter,
        ).count
    else:
        live = 0
    if live == 0 and expected_points > 0:
        return f"store is empty but cache expects {expected_points} points"
    if live < expected_points:
        missing = expected_points - live
        return (
            f"store has {live} of {expected_points} expected points "
            f"({missing} missing)"
        )
    return None


def sync_folder(
    root: Path = DOCS_DIR,
    reset: bool = False,
    auto_prune: bool = True,
    on_progress: Callable[..., None] | None = None,
) -> dict:
    """Scan ``root`` and index only new/changed files (metadata-first, progressive)."""
    from app.indexing.metadata import get_cache
    from app.indexing.scanner import snapshot

    with _SYNC_LOCK:
        root = _resolve_root(root)
        scope = normalize_root(root)
        client = get_client()
        cache = get_cache()

        if reset:
            # Order matters: clear the cache BEFORE dropping the points it points at,
            # so a crash cannot leave an empty store trusted forever.
            cache.clear()

        with INDEX_LOCK:
            recreated = _ensure_collection(client, reset=reset)

        # Mechanism 1: metadata only (no file contents are opened here).
        files = snapshot(root)
        cached = cache.rows(scope)
        diff = cache.diff(scope, files, INDEX_VERSION, force=reset or recreated)

        # Self-heal: the physical store is the source of truth; an empty/shrunken
        # collection forces a rebuild from the embedding cache.
        heal_reason = _self_heal_reason(client, cached, diff.changed, scope=scope)
        if heal_reason and not (reset or recreated):
            logger.warning(
                "sync: store out of sync with the index cache, re-indexing (%s)",
                heal_reason,
            )
            diff = cache.diff(scope, files, INDEX_VERSION, force=True)

        # Mechanism 2: the hash confirms which "maybe changed" files really changed.
        hashes, changed = _classify_changes(
            cache, scope, cached, files, diff, force=bool(reset or recreated or heal_reason)
        )
        changed.sort(key=lambda rel_path: getattr(files.get(rel_path), "size", 0))

        deleted = diff.deleted
        if deleted:
            remove_paths(deleted)
            _remove_insights(root, deleted)

        total_changed = len(changed)
        if on_progress and total_changed:
            on_progress(done=0, total=total_changed, current="", indexed=0, failed=0)

        committed_indexed: set[str] = set()
        committed_failed: set[str] = set()
        done_count = 0
        outline_updated = 0
        outline_deleted = 0

        def _report_progress(rel_path: str) -> None:
            if on_progress:
                on_progress(
                    done=done_count,
                    total=total_changed,
                    current=rel_path,
                    indexed=len(committed_indexed),
                    failed=len(committed_failed),
                )

        def _on_file_indexed(
            rel_path: str, file_chunks: list[dict], _computed: int
        ) -> None:
            nonlocal done_count, outline_updated
            cache.mark_indexed_many(
                scope,
                [
                    (
                        files[rel_path],
                        hashes[rel_path],
                        len(file_chunks),
                        INDEX_VERSION,
                    )
                ],
            )
            if not file_chunks:
                logger.warning(
                    "no extractable text in %s (scanned/image PDF?)", rel_path
                )
            card_res = _sync_outlines(
                root,
                {rel_path: hashes[rel_path]},
                {rel_path: file_chunks},
                [],
            )
            outline_updated += int(card_res.get("updated", 0))
            committed_indexed.add(rel_path)
            done_count += 1
            _report_progress(rel_path)

        def _on_file_error(rel_path: str, message: str) -> None:
            nonlocal done_count
            cache.mark_error(scope, files.get(rel_path), rel_path, message, INDEX_VERSION)
            committed_failed.add(rel_path)
            done_count += 1
            _report_progress(rel_path)

        chunks, embeddings_computed, failed = index_paths_detailed(
            root,
            changed,
            on_file_indexed=_on_file_indexed,
            on_file_error=_on_file_error,
        )
        chunks_by_path = _group_by_path(chunks)

        # Fallback for callers/tests that replace index_paths_detailed without callbacks.
        remaining_indexed = [
            rel_path
            for rel_path in changed
            if rel_path not in failed and rel_path not in committed_indexed
        ]
        if remaining_indexed:
            cache.mark_indexed_many(
                scope,
                [
                    (
                        files[rel_path],
                        hashes[rel_path],
                        len(chunks_by_path.get(rel_path, [])),
                        INDEX_VERSION,
                    )
                    for rel_path in remaining_indexed
                ],
            )
            for rel_path in remaining_indexed:
                if not chunks_by_path.get(rel_path):
                    logger.warning(
                        "no extractable text in %s (scanned/image PDF?)", rel_path
                    )
        for rel_path, message in failed.items():
            if rel_path not in committed_failed:
                cache.mark_error(
                    scope, files.get(rel_path), rel_path, message, INDEX_VERSION
                )
        if deleted:
            cache.remove(scope, deleted)

        if remaining_indexed or deleted:
            remaining_hashes = {rel_path: hashes[rel_path] for rel_path in remaining_indexed}
            remaining_chunks = {
                rel_path: chunks_by_path[rel_path]
                for rel_path in remaining_indexed
                if rel_path in chunks_by_path
            }
            card_res = _sync_outlines(root, remaining_hashes, remaining_chunks, deleted)
            outline_updated += int(card_res.get("updated", 0))
            outline_deleted += int(card_res.get("deleted", 0))

        stats_cards = {"updated": outline_updated, "deleted": outline_deleted}

        stats = {
            "files": len(files),
            "changed": len(changed),
            "deleted": len(deleted),
            "chunks_reindexed": len(chunks),
            "embeddings_computed": embeddings_computed,
            "outlines": stats_cards,
            "failed": failed,
        }
        if heal_reason and not (reset or recreated):
            stats["self_healed"] = heal_reason

        cache.set_scope_state(
            scope,
            scanned=True,
            synced=True,
            stats=json.dumps(stats, ensure_ascii=False),
        )

        if auto_prune:
            _prune_cache_after_heal(client, stats)
        return stats
