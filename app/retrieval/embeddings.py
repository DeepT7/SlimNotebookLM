"""Embedding client: provider-agnostic batched OpenAI-compatible calls with retry and auto-dim."""

import re
import threading
import time

from dotenv import load_dotenv
import requests
from requests.adapters import HTTPAdapter

from app.core import providers
from app.core.config import (
    EMBED_BASE_DELAY,
    EMBED_MAX_RETRIES,
    EMBED_REQUEST_TIMEOUT,
    EMBEDDING_DIM,
    INDEX_DIR,
    OPENROUTER_EMBEDDING_MODEL,
    RETRYABLE_STATUS_CODES,
)
from app.retrieval.embedding_cache_store import get_embedding_cache

load_dotenv()

# Re-exported under original names; canonical values live in config.
MAX_RETRIES = EMBED_MAX_RETRIES
BASE_DELAY = EMBED_BASE_DELAY

# Network errors that never carry an HTTP status but are worth retrying.
_RETRYABLE_EXCEPTIONS = (requests.ConnectionError, requests.Timeout)

_THREAD_LOCAL = threading.local()


def _get_session() -> requests.Session:
    """Return a thread-local Session with HTTP connection pooling."""
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _THREAD_LOCAL.session = session
    return session


def _is_retryable(error: Exception) -> bool:
    """True for transient network errors and the configured retryable statuses."""
    if isinstance(error, _RETRYABLE_EXCEPTIONS):
        return True
    match = re.search(r"HTTP (\d{3})", str(error))
    return bool(match) and int(match.group(1)) in RETRYABLE_STATUS_CODES


def _embed_batch_endpoint(
    texts: list[str],
    endpoint: providers.ResolvedEndpoint,
) -> list[list[float]]:
    """Embed a batch through any OpenAI-compatible ``/embeddings`` endpoint."""
    if endpoint.requires_api_key and not endpoint.api_key:
        if endpoint.provider_id == "openrouter" or endpoint.kind == "openrouter":
            raise RuntimeError("Set OPENROUTER_API_KEY before using the OpenRouter provider.")
        raise RuntimeError(f"API key required for embedding provider '{endpoint.provider_id}'.")

    url = f"{endpoint.base_url.rstrip('/')}/embeddings"
    headers = {"Content-Type": "application/json"}
    if endpoint.api_key:
        headers["Authorization"] = f"Bearer {endpoint.api_key}"
    payload = {"model": endpoint.model, "input": texts}

    for attempt in range(MAX_RETRIES):
        try:
            response = _get_session().post(
                url, headers=headers, json=payload, timeout=EMBED_REQUEST_TIMEOUT
            )
            if response.status_code in RETRYABLE_STATUS_CODES:
                raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
            response.raise_for_status()
            data = response.json().get("data", [])
            if len(data) != len(texts):
                raise ValueError(f"Expected {len(texts)} embeddings, got {len(data)}")
            data.sort(key=lambda item: item.get("index", 0))
            return [list(item["embedding"]) for item in data]
        except Exception as error:
            if attempt == MAX_RETRIES - 1 or not _is_retryable(error):
                raise
            delay = BASE_DELAY * (2**attempt)
            print(
                f"embed_batch({endpoint.provider_id}) retry {attempt + 1}/{MAX_RETRIES} "
                f"after {delay:.0f}s: {error}"
            )
            time.sleep(delay)

    raise RuntimeError(f"embed_batch({endpoint.provider_id}) failed after retries.")


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts through the configured embedding provider."""
    endpoint = providers.resolve_embedding_endpoint()
    return _embed_batch_endpoint(texts, endpoint)


def record_model() -> str:
    """Model string stored alongside embeddings, used to scope the cache."""
    endpoint = providers.resolve_embedding_endpoint()
    if endpoint.provider_id == "openrouter" and endpoint.model == OPENROUTER_EMBEDDING_MODEL:
        return endpoint.model
    return providers.make_model_ref(endpoint.provider_id, endpoint.model)


def detect_embedding_dim() -> int:
    """Resolve or auto-detect the active embedding model's vector dimension."""
    endpoint = providers.resolve_embedding_endpoint()
    ref = providers.make_model_ref(endpoint.provider_id, endpoint.model)

    cached_dim = providers.get_embedding_dim(ref)
    if cached_dim:
        return cached_dim

    cache_db = INDEX_DIR / "metadata.sqlite3"
    if cache_db.exists():
        sql_dim = get_embedding_cache(cache_db).get_dim(record_model())
        if sql_dim:
            providers.set_embedding_dim(ref, sql_dim)
            return sql_dim

    if endpoint.provider_id == "openrouter" and endpoint.model == OPENROUTER_EMBEDDING_MODEL:
        return int(EMBEDDING_DIM)

    vectors = embed_texts(["dimension probe"])
    if not vectors or not vectors[0]:
        raise RuntimeError(f"Embedding probe returned no vector for {ref}.")
    dim = len(vectors[0])
    providers.set_embedding_dim(ref, dim)
    return dim
