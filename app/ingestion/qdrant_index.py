"""Qdrant collection management and the single-file write path."""

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import functools
import multiprocessing
import threading
from pathlib import Path
from typing import Callable, Iterable

from qdrant_client import QdrantClient
from qdrant_client.http import models

from app.core.config import (
    DENSE_VECTOR_NAME,
    EMBED_BATCH_SIZE,
    EMBED_MAX_WORKERS,
    INDEX_DIR,
    PARSE_MAX_WORKERS,
    SCROLL_PAGE_SIZE,
    SPARSE_MODEL,
    SPARSE_VECTOR_NAME,
    UPSERT_BATCH_SIZE,
)
from app.ingestion.chunking import build_chunks_for_file
from app.ingestion.identity import file_id_for, point_id_for
from app.ingestion.raw_assets import remove_raw_assets
from app.retrieval.embedding_cache_store import get_embedding_cache, text_hash
from app.retrieval.embeddings import detect_embedding_dim, embed_texts, record_model
from app.retrieval.store import active_collection_name, collection_exists, get_client

# Deterministic embeddings now live next to the file state, in SQLite.
CACHE_DB_PATH = INDEX_DIR / "metadata.sqlite3"

# Re-exported under the original name: the canonical value lives in config.
BATCH_SIZE = EMBED_BATCH_SIZE

# One writer at a time, reentrant so sync_folder -> index_paths / remove_paths can nest.
INDEX_LOCK = threading.RLock()


def _serialized(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with INDEX_LOCK:
            return fn(*args, **kwargs)

    return wrapper


# --------------------------------------------------------------------------- #
# Collection schema
# --------------------------------------------------------------------------- #
def _ensure_collection(client: QdrantClient, reset: bool = False) -> bool:
    """Ensure the active collection exists; return True when points must be rebuilt.

    A schema change on a non-empty collection raises instead of deleting data.
    """
    collection = active_collection_name()
    exists = collection_exists(client, collection)
    recreated = False

    if exists and reset:
        client.delete_collection(collection_name=collection)
        exists = False
        recreated = True

    dim = detect_embedding_dim()

    if exists:
        params = client.get_collection(collection).config.params
        dense = params.vectors if isinstance(params.vectors, dict) else {}
        sparse = params.sparse_vectors if isinstance(params.sparse_vectors, dict) else {}
        dense_ok = DENSE_VECTOR_NAME in dense and dense[DENSE_VECTOR_NAME].size == dim
        sparse_ok = SPARSE_VECTOR_NAME in sparse
        if not (dense_ok and sparse_ok):
            # Dense-dim or sparse-vector change invalidates the stored points.
            count = client.count(collection_name=collection).count
            if count > 0:
                raise RuntimeError(
                    "Qdrant collection "
                    f"'{collection}' schema no longer matches the "
                    "current embedding setup (dense dim / sparse vector) but it "
                    f"still holds {count} points. Refusing to delete them "
                    "automatically. Rebuild explicitly with "
                    "`python -m app.ingestion.folder --reset`, or point at a "
                    "fresh store via DOCINTEL_STORE__QDRANT_PATH."
                )
            print(
                "collection schema changed (dense dim / sparse vector) on an "
                "empty collection; recreating it"
            )
            client.delete_collection(collection_name=collection)
            exists = False
            recreated = True

    if not exists:
        client.create_collection(
            collection_name=collection,
            vectors_config={
                DENSE_VECTOR_NAME: models.VectorParams(
                    size=dim, distance=models.Distance.COSINE
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: models.SparseVectorParams(modifier=models.Modifier.IDF)
            },
        )
        # A new empty collection means the caller must re-index.
        recreated = True
    return recreated


def _delete_file_points(client: QdrantClient, file_id: str) -> None:
    collection = active_collection_name()
    if not collection_exists(client, collection):
        return
    client.delete(
        collection_name=collection,
        points_selector=models.Filter(
            must=[models.FieldCondition(key="file_id", match=models.MatchValue(value=file_id))]
        ),
    )


# --------------------------------------------------------------------------- #
# Chunk -> point
# --------------------------------------------------------------------------- #
def _chunk_payload(chunk: dict) -> dict:
    """The payload stored with a point (retrieval reads these fields)."""
    return {
        "chunk_id": chunk["chunk_id"],
        "file_id": chunk["file_id"],
        "root": chunk["root"],
        "path": chunk["path"],
        "url": chunk["url"],
        "title": chunk["title"],
        "file_name": chunk.get("file_name"),
        "section_heading": chunk["section_heading"],
        "section_level": chunk.get("section_level", 1),
        "section_depth": chunk.get("section_depth", 1),
        "breadcrumbs": chunk.get("breadcrumbs", []),
        "breadcrumb_levels": chunk.get("breadcrumb_levels", []),
        "section_id": chunk["section_id"],
        "section_ancestors": chunk.get("section_ancestors", []),
        "section_titles": chunk.get("section_titles", []),
        "section_depths": chunk.get("section_depths", []),
        "section_numbers": chunk.get("section_numbers", []),
        "section_title_clean": chunk.get("section_title_clean"),
        "section_number": chunk.get("section_number", ""),
        "raw_heading": chunk.get("raw_heading"),
        "chunk_type": chunk.get("chunk_type", "text"),
        "context_header": chunk.get("context_header"),
        "doc_type": chunk["doc_type"],
        "char_count": chunk["char_count"],
        "text": chunk["text"],
        "page": chunk.get("page"),
        "caption": chunk.get("caption"),
        "table_number": chunk.get("table_number"),
        "asset_id": chunk.get("asset_id"),
        "asset_path": chunk.get("asset_path"),
        "headers": chunk.get("headers"),
        "row_count": chunk.get("row_count"),
    }


def _chunk_point(chunk: dict, embeddings: dict[str, list[float]]) -> models.PointStruct:
    """A point carrying both the dense and the BM25 sparse vector."""
    return models.PointStruct(
        id=point_id_for(chunk["chunk_id"]),
        vector={
            DENSE_VECTOR_NAME: embeddings[chunk["text"]],
            SPARSE_VECTOR_NAME: models.Document(text=chunk["text"], model=SPARSE_MODEL),
        },
        payload=_chunk_payload(chunk),
    )


# --------------------------------------------------------------------------- #
# Embed + upsert
# --------------------------------------------------------------------------- #
def _compute_embeddings(chunks: list[dict]) -> tuple[dict[str, list[float]], int]:
    """Compute embeddings for uncached chunks (parallel HTTP, single-threaded cache writes)."""
    if not chunks:
        return {}, 0

    model = record_model()
    cache = get_embedding_cache(CACHE_DB_PATH)
    embeddings = cache.get_many([chunk["text"] for chunk in chunks], model)
    pending_texts = list(
        dict.fromkeys(chunk["text"] for chunk in chunks if chunk["text"] not in embeddings)
    )
    batches = [
        pending_texts[start : start + BATCH_SIZE]
        for start in range(0, len(pending_texts), BATCH_SIZE)
    ]

    def _record_batch(batch: list[str], vectors: list[list[float]]) -> None:
        cache.put_many(list(zip(batch, vectors)), model)
        for text, vector in zip(batch, vectors):
            embeddings[text] = vector

    if len(batches) <= 1 or EMBED_MAX_WORKERS <= 1:
        for batch in batches:
            _record_batch(batch, embed_texts(batch))
    else:
        max_workers = min(EMBED_MAX_WORKERS, len(batches))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_batch = {
                executor.submit(embed_texts, batch): batch for batch in batches
            }
            for future in as_completed(future_to_batch):
                batch = future_to_batch[future]
                _record_batch(batch, future.result())

    return embeddings, len(pending_texts)


def _upsert_points(
    client: QdrantClient, chunks: list[dict], embeddings: dict[str, list[float]]
) -> None:
    """Build Qdrant points and upsert them in batches."""
    if not chunks:
        return
    collection = active_collection_name()
    points = [_chunk_point(chunk, embeddings) for chunk in chunks]
    for start in range(0, len(points), UPSERT_BATCH_SIZE):
        client.upsert(
            collection_name=collection,
            points=points[start : start + UPSERT_BATCH_SIZE],
        )


def _embed_chunks(chunks: list[dict]) -> int:
    """Embed chunks whose text is not cached yet, then upsert all of them."""
    if not chunks:
        return 0
    embeddings, computed = _compute_embeddings(chunks)
    _upsert_points(get_client(), chunks, embeddings)
    return computed


def _parse_one_file(root_str: str, rel_path: str) -> tuple[str, list[dict], str | None]:
    """Top-level picklable worker: parse and chunk one file without touching Qdrant/SQLite."""
    path = Path(root_str) / rel_path
    if not path.is_file():
        return rel_path, [], None
    try:
        return rel_path, build_chunks_for_file(Path(root_str), path), None
    except Exception as error:
        return rel_path, [], _describe_parse_error(error)


def commit_file_chunks(rel_path: str, file_chunks: list[dict]) -> int:
    """Embed chunks (parallel HTTP) and atomically replace one file's points in Qdrant."""
    embeddings, computed = _compute_embeddings(file_chunks) if file_chunks else ({}, 0)
    client = get_client()
    with INDEX_LOCK:
        _delete_file_points(client, file_id_for(rel_path))
        if file_chunks:
            _upsert_points(client, file_chunks, embeddings)
    return computed


# --------------------------------------------------------------------------- #
# Public single-file operations
# --------------------------------------------------------------------------- #
@_serialized
def remove_paths(rel_paths: Iterable[str]) -> int:
    """Drop every vector that belongs to the given relative file paths."""
    paths = list(dict.fromkeys(rel_paths))
    if not paths:
        return 0
    client = get_client()
    _ensure_collection(client)
    for rel_path in paths:
        _delete_file_points(client, file_id_for(rel_path))
        remove_raw_assets(rel_path)
    return len(paths)


@_serialized
def index_paths(root: Path, rel_paths: Iterable[str]) -> tuple[list[dict], int]:
    """Index specific files; returns ``(chunks, embeddings_computed)``.

    Files that cannot be parsed are skipped rather than aborting the batch.
    """
    chunks, embeddings_computed, _ = index_paths_detailed(root, rel_paths)
    return chunks, embeddings_computed


def index_paths_detailed(
    root: Path,
    rel_paths: Iterable[str],
    *,
    on_file_indexed: Callable[[str, list[dict], int], None] | None = None,
    on_file_error: Callable[[str, str], None] | None = None,
) -> tuple[list[dict], int, dict[str, str]]:
    """Like ``index_paths`` but also returns ``{rel_path: error}`` for failures.

    Parses files in parallel across CPU worker processes and commits each file
    progressively as soon as its chunks are ready.
    """
    root = Path(root)
    paths = list(dict.fromkeys(rel_paths))
    if not paths:
        return [], 0, {}

    client = get_client()
    with INDEX_LOCK:
        _ensure_collection(client)

    chunks: list[dict] = []
    errors: dict[str, str] = {}
    embeddings_computed = 0

    def _handle_parsed(rel_path: str, file_chunks: list[dict], err: str | None) -> None:
        nonlocal embeddings_computed
        if err is not None:
            errors[rel_path] = err
            print(f"warning: could not index {rel_path}: {err}")
            if on_file_error is not None:
                on_file_error(rel_path, err)
            return
        computed = commit_file_chunks(rel_path, file_chunks)
        embeddings_computed += computed
        chunks.extend(file_chunks)
        if on_file_indexed is not None:
            on_file_indexed(rel_path, file_chunks, computed)

    root_str = str(root)
    if len(paths) <= 1 or PARSE_MAX_WORKERS <= 1:
        for rel_path in paths:
            _handle_parsed(*_parse_one_file(root_str, rel_path))
    else:
        max_workers = min(PARSE_MAX_WORKERS, len(paths))
        with ProcessPoolExecutor(
            max_workers=max_workers,
            mp_context=multiprocessing.get_context("spawn"),
        ) as executor:
            futures = [
                executor.submit(_parse_one_file, root_str, rel_path)
                for rel_path in paths
            ]
            for future in as_completed(futures):
                _handle_parsed(*future.result())

    return chunks, embeddings_computed, errors


def _describe_parse_error(error: Exception) -> str:
    message = str(error).strip()
    return message or type(error).__name__


# --------------------------------------------------------------------------- #
# Embedding-cache maintenance
# --------------------------------------------------------------------------- #
def _live_text_hashes(client) -> set[str]:
    """Text digests of every chunk currently in the collection."""
    collection = active_collection_name()
    if not collection_exists(client, collection):
        return set()
    live: set[str] = set()
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=collection,
            limit=SCROLL_PAGE_SIZE,
            offset=offset,
            with_payload=["text"],
            with_vectors=False,
        )
        for point in points:
            text = (point.payload or {}).get("text")
            if text:
                live.add(text_hash(text))
        if offset is None:
            break
    return live


def prune_cache() -> dict:
    """Drop cached vectors the current index no longer references."""
    cache = get_embedding_cache(CACHE_DB_PATH)
    return cache.prune(_live_text_hashes(get_client()), record_model())


def cache_line_count() -> int:
    """Number of cached vectors (name kept for the caller's prune threshold)."""
    return get_embedding_cache(CACHE_DB_PATH).count(record_model())
