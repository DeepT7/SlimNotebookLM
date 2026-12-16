"""HTTP routes for multi-provider configuration, discovery, and role defaults."""

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import app_state
from app.core import providers
from app.core.scope import normalize_root
from app.retrieval.store import active_collection_name, collection_exists, get_client

router = APIRouter(prefix="/api/providers", tags=["providers"])


class ProviderUpsertRequest(BaseModel):
    id: Optional[str] = None
    kind: str = "custom"
    name: str = ""
    base_url: str = ""
    api_key: Optional[str] = None
    enabled: bool = True


class ProviderTestRequest(BaseModel):
    provider_id: Optional[str] = None
    kind: str = "custom"
    base_url: str = ""
    api_key: str = ""


class ModelItemRequest(BaseModel):
    provider_id: str
    model: str
    type: str = "language"
    context_window: Optional[int] = None


class ModelsAddRequest(BaseModel):
    models: list[ModelItemRequest]


class DefaultsUpdateRequest(BaseModel):
    generation: Optional[list[str]] = None
    utility: Optional[list[str]] = None
    vision: Optional[list[str]] = None
    embedding: Optional[str] = None


def _payload(extra: dict | None = None) -> dict:
    data = providers.list_public_config()
    data["active_collection"] = active_collection_name()
    data["embedding_dim"] = providers.get_embedding_dim()
    if extra:
        data.update(extra)
    return data


def _scope_needs_sync(collection: str) -> bool:
    scope = app_state.get_scope()
    if not scope:
        return False
    try:
        from qdrant_client.http import models as qmodels

        client = get_client()
        if not collection_exists(client, collection):
            return True
        cond = qmodels.FieldCondition(key="root", match=qmodels.MatchValue(value=normalize_root(scope)))
        return client.count(collection_name=collection, count_filter=qmodels.Filter(must=[cond])).count == 0
    except Exception:
        return True


@router.get("")
def get_providers() -> dict:
    return _payload()


@router.post("")
def upsert_provider(req: ProviderUpsertRequest) -> dict:
    try:
        providers.upsert_provider(
            provider_id=req.id, kind=req.kind, name=req.name,
            base_url=req.base_url, api_key=req.api_key, enabled=req.enabled,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    return _payload()


@router.delete("/models")
def delete_model(ref: str) -> dict:
    try:
        providers.delete_model(ref)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err))
    return _payload()


@router.delete("/{provider_id}")
def delete_provider(provider_id: str) -> dict:
    try:
        providers.delete_provider(provider_id)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err))
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    return _payload()


@router.post("/test")
def test_provider(req: ProviderTestRequest) -> dict:
    return providers.test_provider_connection(
        provider_id=req.provider_id, kind=req.kind, base_url=req.base_url, api_key=req.api_key,
    )


@router.post("/{provider_id}/discover")
def discover_models(provider_id: str) -> dict:
    try:
        return {"models": providers.discover_provider_models(provider_id)}
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err))
    except (ValueError, RuntimeError) as err:
        raise HTTPException(status_code=400, detail=str(err))
    except Exception as err:
        raise HTTPException(status_code=502, detail=str(err))


@router.post("/models")
def add_models(req: ModelsAddRequest) -> dict:
    try:
        providers.add_models([m.model_dump() for m in req.models])
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err))
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    return _payload()


@router.post("/defaults")
def update_defaults(req: DefaultsUpdateRequest) -> dict:
    before = providers.get_embedding_model_ref()
    providers.update_defaults(
        generation=req.generation, utility=req.utility, vision=req.vision, embedding=req.embedding,
    )
    changed = before != providers.get_embedding_model_ref()
    needs_sync = _scope_needs_sync(active_collection_name()) if changed else False
    return _payload({"embedding_changed": changed, "needs_sync": needs_sync})
