"""Capability: list the documents that belong to a scope."""

from qdrant_client.http import models

from app.core.config import SCROLL_PAGE_SIZE, SCROLL_PAGE_SIZE_LARGE
from app.core.scope import normalize_root
from app.retrieval.store import active_collection_name, collection_exists, get_client


def list_sources(scope: str) -> list[dict]:
    """Return the distinct files indexed under ``scope`` (metadata only)."""
    if not scope:
        return []

    root = normalize_root(scope)
    qfilter = models.Filter(
        must=[models.FieldCondition(key="root", match=models.MatchValue(value=root))]
    )

    client = get_client()
    collection = active_collection_name()
    if not collection_exists(client, collection):
        return []

    seen: dict[str, dict] = {}
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=collection,
            limit=SCROLL_PAGE_SIZE,
            offset=offset,
            with_payload=True,
            with_vectors=False,
            scroll_filter=qfilter,
        )
        for point in points:
            payload = point.payload or {}
            path = payload.get("path")
            if not path or path in seen:
                continue
            seen[path] = {
                "path": path,
                "title": payload.get("title", path),
                "file_id": payload.get("file_id"),
            }
        if offset is None:
            break

    return sorted(seen.values(), key=lambda item: item["path"])


def file_chunks(root: str, rel_path: str) -> list[dict]:
    """All indexed chunks of one file, in document order."""
    qfilter = models.Filter(
        must=[
            models.FieldCondition(key="root", match=models.MatchValue(value=root)),
            models.FieldCondition(key="path", match=models.MatchValue(value=rel_path)),
        ]
    )
    client = get_client()
    collection = active_collection_name()
    if not collection_exists(client, collection):
        return []
    points: list = []
    offset = None
    # Page through the whole file; a single ``limit`` would truncate large files
    # and yield a wrong summary.
    while True:
        page, offset = client.scroll(
            collection_name=collection,
            limit=SCROLL_PAGE_SIZE_LARGE,
            offset=offset,
            with_payload=True,
            with_vectors=False,
            scroll_filter=qfilter,
        )
        points.extend(page)
        if offset is None:
            break

    def order(point) -> int:
        chunk_id = (point.payload or {}).get("chunk_id", "")
        try:
            return int(chunk_id.rsplit(":", 1)[1])
        except (IndexError, ValueError):
            return 0

    return [p.payload or {} for p in sorted(points, key=order)]
