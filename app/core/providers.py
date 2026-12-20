"""Multi-provider OpenAI-compatible registry, model catalog, and role defaults."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import threading
from typing import Any

import requests

from app.core.config import (
    EMBEDDING_DIM,
    OPENROUTER_BASE_URL,
    OPENROUTER_CONTEXT_WINDOWS,
    OPENROUTER_EMBEDDING_MODEL,
    OPENROUTER_GENERATION_MODELS,
    OPENROUTER_UTILITY_MODELS,
    OPENROUTER_VISION_MODELS,
    settings,
)
from app.core.config.base import env_str, split_csv

PROVIDERS_PATH: Path = settings.paths.data_dir / "providers.json"
_LOCK = threading.RLock()
_REF_SEP = "::"
_VALID_ROLES = ("generation", "utility", "vision")
_VALID_TYPES = ("language", "vision", "embedding")


@dataclass(frozen=True)
class ProviderPreset:
    kind: str
    name: str
    base_url: str
    requires_api_key: bool
    env_key: str
    supports_embeddings: bool = True


PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "openrouter": ProviderPreset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", True, "OPENROUTER_API_KEY"),
    "openai": ProviderPreset("openai", "OpenAI", "https://api.openai.com/v1", True, "OPENAI_API_KEY"),
    "gemini": ProviderPreset("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", True, "GEMINI_API_KEY"),
    "deepseek": ProviderPreset("deepseek", "DeepSeek", "https://api.deepseek.com/v1", True, "DEEPSEEK_API_KEY", False),
    "groq": ProviderPreset("groq", "Groq", "https://api.groq.com/openai/v1", True, "GROQ_API_KEY", False),
    "ollama": ProviderPreset("ollama", "Ollama (Local)", "http://localhost:11434/v1", False, ""),
    "lmstudio": ProviderPreset("lmstudio", "LM Studio (Local)", "http://localhost:1234/v1", False, ""),
    "vllm": ProviderPreset("vllm", "vLLM (Local)", "http://localhost:8000/v1", False, ""),
    "custom": ProviderPreset("custom", "Custom OpenAI-Compatible", "", False, ""),
}


@dataclass(frozen=True)
class ResolvedEndpoint:
    provider_id: str
    kind: str
    base_url: str
    api_key: str
    model: str
    context_window: int | None = None
    raw_ref: str = ""
    requires_api_key: bool = True

    @property
    def is_openrouter(self) -> bool:
        return self.kind == "openrouter" or "openrouter.ai" in self.base_url.lower()


def split_model_ref(ref: str) -> tuple[str | None, str]:
    raw = str(ref or "").strip()
    if _REF_SEP in raw:
        pid, _, mid = raw.partition(_REF_SEP)
        if pid.strip():
            return pid.strip(), mid.strip()
    return None, raw


def make_model_ref(provider_id: str, model_id: str) -> str:
    return f"{provider_id.strip()}{_REF_SEP}{model_id.strip()}"


def _preset(kind: str) -> ProviderPreset:
    return PROVIDER_PRESETS.get(str(kind or "custom").strip().lower(), PROVIDER_PRESETS["custom"])


def _norm_url(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", str(value or "").strip().lower()).strip("-") or "custom"


def _pos_int(value: Any) -> int | None:
    try:
        num = int(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _mask_key(key: str) -> str:
    k = str(key or "").strip()
    if not k:
        return ""
    return "•" * len(k) if len(k) <= 8 else f"{k[:4]}…{k[-4:]}"


def _env_list(name: str, fallback: list[str]) -> list[str]:
    raw = env_str(name)
    parsed = split_csv(raw) if raw else None
    return list(parsed) if isinstance(parsed, list) else list(fallback)


def _clean_provider(pid: str, item: dict[str, Any]) -> dict[str, Any]:
    kind = str(item.get("kind") or "custom").strip().lower()
    if kind not in PROVIDER_PRESETS:
        kind = "custom"
    preset = _preset(kind)
    return {
        "id": _slug(item.get("id") or pid),
        "kind": kind,
        "name": str(item.get("name") or preset.name).strip() or preset.name,
        "base_url": _norm_url(item.get("base_url") or preset.base_url),
        "api_key": str(item.get("api_key") or "").strip(),
        "enabled": bool(item.get("enabled", True)),
    }


def _clean_model(item: dict[str, Any]) -> dict[str, Any] | None:
    pid = str(item.get("provider_id") or "").strip()
    mid = str(item.get("model") or "").strip()
    if not pid or not mid:
        r_pid, r_mid = split_model_ref(str(item.get("ref") or ""))
        pid, mid = pid or (r_pid or ""), mid or r_mid
    if not pid or not mid:
        return None
    mtype = str(item.get("type") or "language").strip().lower()
    entry: dict[str, Any] = {
        "ref": make_model_ref(pid, mid),
        "provider_id": pid,
        "model": mid,
        "type": mtype if mtype in _VALID_TYPES else "language",
    }
    ctx = _pos_int(item.get("context_window")) or _pos_int(OPENROUTER_CONTEXT_WINDOWS.get(mid))
    if ctx:
        entry["context_window"] = ctx
    return entry


def _synthesize_defaults() -> dict[str, Any]:
    llm_base = _norm_url(env_str("LLM_BASE_URL", default=OPENROUTER_BASE_URL))
    llm_kind = "openrouter" if "openrouter.ai" in llm_base.lower() else "custom"
    providers: dict[str, dict[str, Any]] = {
        llm_kind: _clean_provider(llm_kind, {"kind": llm_kind, "base_url": llm_base})
    }

    emb_base = _norm_url(env_str("EMBEDDING_BASE_URL", default=llm_base))
    emb_model = env_str("EMBEDDING_MODEL", default=OPENROUTER_EMBEDDING_MODEL)
    emb_dim = _pos_int(env_str("EMBEDDING_DIM"))
    if emb_dim is None and emb_base == _norm_url(OPENROUTER_BASE_URL) and emb_model == OPENROUTER_EMBEDDING_MODEL:
        emb_dim = int(EMBEDDING_DIM)

    if emb_base == llm_base:
        emb_pid = llm_kind
    elif "openrouter.ai" in emb_base.lower():
        emb_pid = "openrouter"
        providers.setdefault("openrouter", _clean_provider("openrouter", {"kind": "openrouter", "base_url": emb_base}))
    else:
        emb_pid = "embedding_custom"
        providers[emb_pid] = _clean_provider(emb_pid, {"kind": "custom", "name": "Custom Embeddings", "base_url": emb_base})

    models: list[dict[str, Any]] = []
    seen: set[str] = set()

    def reg(pid: str, raw: str, mtype: str) -> str:
        r_pid, mid = split_model_ref(raw)
        entry = _clean_model({"provider_id": r_pid or pid, "model": mid, "type": mtype})
        if not entry:
            return ""
        if entry["ref"] not in seen:
            seen.add(entry["ref"])
            models.append(entry)
        return entry["ref"]

    gen = [r for m in _env_list("LLM_GENERATION_MODELS", list(OPENROUTER_GENERATION_MODELS)) if (r := reg(llm_kind, m, "language"))]
    util = [r for m in _env_list("LLM_UTILITY_MODELS", list(OPENROUTER_UTILITY_MODELS)) if (r := reg(llm_kind, m, "language"))]
    vis = [r for m in _env_list("LLM_VISION_MODELS", list(OPENROUTER_VISION_MODELS)) if (r := reg(llm_kind, m, "vision"))]
    emb_ref = reg(emb_pid, emb_model, "embedding") if emb_model else ""

    return {
        "providers": providers,
        "models": models,
        "defaults": {"generation": gen, "utility": util, "vision": vis, "embedding": emb_ref},
        "embedding_dims": {emb_ref: emb_dim} if emb_ref and emb_dim else {},
    }


def _normalize_store(raw: Any) -> dict[str, Any]:
    base = _synthesize_defaults()
    if not isinstance(raw, dict):
        return base
    if isinstance(raw.get("providers"), dict) and raw["providers"]:
        provs = {_clean_provider(k, v)["id"]: _clean_provider(k, v) for k, v in raw["providers"].items() if isinstance(v, dict)}
        if provs:
            base["providers"] = provs
    if isinstance(raw.get("models"), list):
        seen: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for item in raw["models"]:
            entry = _clean_model(item) if isinstance(item, dict) else None
            if entry and entry["ref"] not in seen:
                seen.add(entry["ref"])
                cleaned.append(entry)
        base["models"] = cleaned
    if isinstance(raw.get("defaults"), dict):
        for role in _VALID_ROLES:
            if isinstance(raw["defaults"].get(role), list):
                base["defaults"][role] = [str(v).strip() for v in raw["defaults"][role] if str(v).strip()]
        if isinstance(raw["defaults"].get("embedding"), str):
            base["defaults"]["embedding"] = raw["defaults"]["embedding"].strip()
    if isinstance(raw.get("embedding_dims"), dict):
        base["embedding_dims"] = {str(k): dim for k, v in raw["embedding_dims"].items() if (dim := _pos_int(v))}
    return base


def _load() -> dict[str, Any]:
    with _LOCK:
        if not PROVIDERS_PATH.exists():
            return _synthesize_defaults()
        try:
            return _normalize_store(json.loads(PROVIDERS_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            return _synthesize_defaults()


def _save(data: dict[str, Any]) -> None:
    PROVIDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROVIDERS_PATH.with_name(PROVIDERS_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PROVIDERS_PATH)
    try:
        os.chmod(PROVIDERS_PATH, 0o600)
    except OSError:
        pass


def _mutate(fn) -> Any:
    with _LOCK:
        store = _load()
        res = fn(store)
        _save(store)
        return res


def _provider_api_key(provider: dict[str, Any], *, is_embedding: bool = False) -> str:
    if stored := str(provider.get("api_key") or "").strip():
        return stored
    kind = str(provider.get("kind") or "custom").lower()
    preset = _preset(kind)
    if preset.env_key and (val := env_str(preset.env_key)):
        return val
    if is_embedding or provider.get("id") == "embedding_custom":
        return env_str("EMBEDDING_API_KEY", "LLM_API_KEY", "OPENROUTER_API_KEY")
    return env_str("LLM_API_KEY", "OPENROUTER_API_KEY") if kind == "custom" else ""


def _default_pid(store: dict[str, Any]) -> str:
    provs = store.get("providers") or {}
    if "openrouter" in provs:
        return "openrouter"
    return next((pid for pid, p in provs.items() if p.get("enabled", True)), next(iter(provs), "openrouter"))


def _find_model(store: dict[str, Any], ref: str) -> dict[str, Any] | None:
    _, mid = split_model_ref(ref)
    models = store.get("models") or []
    return next((m for m in models if m["ref"] == ref), None) or next((m for m in models if m["model"] == mid), None)


def resolve_endpoint(
    model_ref: str,
    *,
    default_provider_id: str | None = None,
    is_embedding: bool = False,
    _store: dict[str, Any] | None = None,
) -> ResolvedEndpoint:
    store = _store if _store is not None else _load()
    pid, mid = split_model_ref(model_ref)
    pid = pid or default_provider_id or _default_pid(store)
    provider = (store.get("providers") or {}).get(pid) or _clean_provider(pid, {"kind": pid if pid in PROVIDER_PRESETS else "openrouter"})
    preset = _preset(provider["kind"])
    raw_ref = make_model_ref(pid, mid) if mid else str(model_ref or "")
    entry = _find_model(store, raw_ref)
    ctx = (entry or {}).get("context_window") or OPENROUTER_CONTEXT_WINDOWS.get(mid)
    return ResolvedEndpoint(
        provider_id=pid,
        kind=provider["kind"],
        base_url=_norm_url(provider.get("base_url") or preset.base_url),
        api_key=_provider_api_key(provider, is_embedding=is_embedding),
        model=mid,
        context_window=_pos_int(ctx),
        raw_ref=str(model_ref or raw_ref),
        requires_api_key=preset.requires_api_key,
    )


def get_role_models(role: str) -> list[str]:
    if role not in _VALID_ROLES:
        raise ValueError(f"Unknown model role: {role}")
    return list((_load().get("defaults") or {}).get(role) or [])


def get_embedding_model_ref() -> str:
    return str((_load().get("defaults") or {}).get("embedding") or "")


def resolve_model_chain(
    role: str, *, preferred: str | None = None, explicit_models: list[str] | None = None
) -> list[ResolvedEndpoint]:
    if role not in _VALID_ROLES:
        raise ValueError(f"Unknown model role: {role}")
    store = _load()
    raw_list = list(explicit_models) if explicit_models is not None else list((store.get("defaults") or {}).get(role) or [])
    choice = (preferred or "").strip()
    if choice and choice.lower() != "auto":
        raw_list = [choice, *[m for m in raw_list if m != choice]]
    default_pid = _default_pid(store)
    return [resolve_endpoint(m, default_provider_id=default_pid, _store=store) for m in raw_list if str(m).strip()]


def resolve_embedding_endpoint() -> ResolvedEndpoint:
    store = _load()
    default_pid = _default_pid(store)
    ref = str((store.get("defaults") or {}).get("embedding") or "").strip() or make_model_ref(default_pid, OPENROUTER_EMBEDDING_MODEL)
    return resolve_endpoint(ref, default_provider_id=default_pid, is_embedding=True)


def get_model_context_window(model_ref: str) -> int | None:
    entry = _find_model(_load(), str(model_ref or "").strip())
    if entry and entry.get("context_window"):
        return int(entry["context_window"])
    _, mid = split_model_ref(model_ref)
    return _pos_int(OPENROUTER_CONTEXT_WINDOWS.get(mid))


def get_embedding_dim(model_ref: str | None = None) -> int | None:
    target = model_ref or get_embedding_model_ref()
    dims = _load().get("embedding_dims") or {}
    pid, mid = split_model_ref(target)
    if dim := (_pos_int(dims.get(target)) or _pos_int(dims.get(mid))):
        return dim
    if (pid in (None, "openrouter")) and mid == OPENROUTER_EMBEDDING_MODEL:
        return int(EMBEDDING_DIM)
    return None


def set_embedding_dim(model_ref: str, dim: int) -> None:
    if dim > 0:
        _mutate(lambda s: s.setdefault("embedding_dims", {}).__setitem__(model_ref, int(dim)))


def _public_from(store: dict[str, Any]) -> dict[str, Any]:
    public_providers = []
    for pid, p in (store.get("providers") or {}).items():
        preset = _preset(p["kind"])
        stored_key = str(p.get("api_key") or "").strip()
        eff_key = _provider_api_key(p)
        public_providers.append(
            {
                "id": pid,
                "kind": p["kind"],
                "name": p.get("name") or preset.name,
                "base_url": p.get("base_url") or "",
                "enabled": bool(p.get("enabled", True)),
                "requires_api_key": preset.requires_api_key,
                "supports_embeddings": preset.supports_embeddings,
                "env_key": preset.env_key,
                "has_api_key": bool(eff_key),
                "stored_api_key": bool(stored_key),
                "env_configured": bool(not stored_key and eff_key),
                "api_key_preview": _mask_key(eff_key),
            }
        )
    presets = [
        {
            "kind": p.kind,
            "name": p.name,
            "base_url": p.base_url,
            "requires_api_key": p.requires_api_key,
            "env_key": p.env_key,
            "supports_embeddings": p.supports_embeddings,
        }
        for p in PROVIDER_PRESETS.values()
    ]
    return {
        "presets": presets,
        "providers": public_providers,
        "models": list(store.get("models") or []),
        "defaults": dict(store.get("defaults") or {}),
        "embedding_dims": dict(store.get("embedding_dims") or {}),
    }


def list_public_config() -> dict[str, Any]:
    return _public_from(_load())


def _scrub_defaults(store: dict[str, Any], removed_refs: set[str]) -> None:
    defaults = store.setdefault("defaults", {})
    for role in _VALID_ROLES:
        defaults[role] = [r for r in (defaults.get(role) or []) if r not in removed_refs]
    if defaults.get("embedding") in removed_refs:
        defaults["embedding"] = next((m["ref"] for m in store.get("models") or [] if m.get("type") == "embedding"), "")


def upsert_provider(
    *,
    provider_id: str | None = None,
    kind: str = "custom",
    name: str = "",
    base_url: str = "",
    api_key: str | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    clean_kind = kind.strip().lower() if kind and kind.strip().lower() in PROVIDER_PRESETS else "custom"
    preset = _preset(clean_kind)

    def apply(store: dict[str, Any]) -> dict[str, Any]:
        provs = store.setdefault("providers", {})
        pid = _slug(provider_id or name or clean_kind)
        if not provider_id and pid in provs and clean_kind == "custom":
            n = 2
            while f"{pid}-{n}" in provs:
                n += 1
            pid = f"{pid}-{n}"
        existing = provs.get(pid, {})
        url = _norm_url(base_url) or existing.get("base_url") or preset.base_url
        if not url:
            raise ValueError("base_url is required for custom providers.")
        provs[pid] = {
            "id": pid,
            "kind": clean_kind,
            "name": (name or existing.get("name") or preset.name).strip(),
            "base_url": url,
            "api_key": api_key.strip() if api_key and api_key.strip() else str(existing.get("api_key") or ""),
            "enabled": bool(enabled),
        }
        return _public_from(store)

    return _mutate(apply)


def delete_provider(provider_id: str) -> dict[str, Any]:
    pid = str(provider_id or "").strip()

    def apply(store: dict[str, Any]) -> dict[str, Any]:
        provs = store.get("providers") or {}
        if pid not in provs:
            raise KeyError(f"Unknown provider: {pid}")
        if len(provs) <= 1:
            raise ValueError("Cannot delete the last remaining provider.")
        provs.pop(pid, None)
        removed = {m["ref"] for m in store.get("models") or [] if m.get("provider_id") == pid}
        store["models"] = [m for m in store.get("models") or [] if m.get("provider_id") != pid]
        _scrub_defaults(store, removed)
        return _public_from(store)

    return _mutate(apply)


def add_models(items: list[dict[str, Any]]) -> dict[str, Any]:
    def apply(store: dict[str, Any]) -> dict[str, Any]:
        provs = store.get("providers") or {}
        models = store.setdefault("models", [])
        by_ref = {m["ref"]: m for m in models}
        for item in items:
            entry = _clean_model(item)
            if not entry:
                raise ValueError("Each model requires provider_id and model.")
            if entry["provider_id"] not in provs:
                raise KeyError(f"Unknown provider: {entry['provider_id']}")
            if entry["ref"] in by_ref:
                by_ref[entry["ref"]].update(entry)
            else:
                models.append(entry)
                by_ref[entry["ref"]] = entry
        return _public_from(store)

    return _mutate(apply)


def delete_model(model_ref: str) -> dict[str, Any]:
    target = str(model_ref or "").strip()

    def apply(store: dict[str, Any]) -> dict[str, Any]:
        before = len(store.get("models") or [])
        store["models"] = [m for m in store.get("models") or [] if m.get("ref") != target]
        if len(store["models"]) == before:
            raise KeyError(f"Unknown model: {target}")
        _scrub_defaults(store, {target})
        return _public_from(store)

    return _mutate(apply)


def update_defaults(
    *,
    generation: list[str] | None = None,
    utility: list[str] | None = None,
    vision: list[str] | None = None,
    embedding: str | None = None,
) -> dict[str, Any]:
    def apply(store: dict[str, Any]) -> dict[str, Any]:
        defaults = store.setdefault("defaults", {})
        for role, val in (("generation", generation), ("utility", utility), ("vision", vision)):
            if val is not None:
                defaults[role] = [str(m).strip() for m in val if str(m).strip()]
        if embedding is not None:
            defaults["embedding"] = str(embedding).strip()
        return _public_from(store)

    return _mutate(apply)


def _infer_model_type(model_id: str, meta: dict[str, Any] | None = None) -> str:
    if isinstance(meta, dict):
        arch = meta.get("architecture") or {}
        if isinstance(arch, dict):
            in_mod = [str(x).lower() for x in (arch.get("input_modalities") or [])]
            out_mod = [str(x).lower() for x in (arch.get("output_modalities") or [])]
            modality = str(arch.get("modality") or "").lower()
            if "embeddings" in out_mod or "embedding" in out_mod or "embed" in modality:
                return "embedding"
            if "image" in in_mod or "+image" in modality:
                return "vision"
    low = model_id.lower()
    if any(t in low for t in ("embed", "bge-", "e5-", "text-embedding")):
        return "embedding"
    if any(t in low for t in ("-vl", "vision", "llava", "pixtral", "gpt-4o", "gemini-1.5", "gemini-2", "claude-3", "claude-4", "internvl", "minicpm-v")):
        return "vision"
    return "language"


def _parse_model_items(raw_items: Any, *, forced_type: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out = []
    for item in raw_items:
        if not isinstance(item, dict) or not (mid := str(item.get("id") or item.get("name") or "").strip()):
            continue
        entry: dict[str, Any] = {"id": mid, "type": forced_type or _infer_model_type(mid, item)}
        if ctx := _pos_int(item.get("context_length") or item.get("max_model_len")):
            entry["context_window"] = ctx
        out.append(entry)
    return out


def _fetch_models_payload(kind: str, base_url: str, api_key: str) -> list[dict[str, Any]]:
    norm = _norm_url(base_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    resp = requests.get(f"{norm}/models", headers=headers, timeout=10)
    if resp.status_code < 400:
        body = resp.json()
        raw_items = body.get("data") if isinstance(body, dict) else body
        if isinstance(raw_items, list):
            out = _parse_model_items(raw_items)
            if kind == "openrouter" or "openrouter.ai" in norm.lower():
                try:
                    emb_resp = requests.get(f"{norm}/embeddings/models", headers=headers, timeout=10)
                    if emb_resp.status_code < 400:
                        emb_body = emb_resp.json()
                        emb_items = emb_body.get("data") if isinstance(emb_body, dict) else emb_body
                        seen = {m["id"] for m in out}
                        for entry in _parse_model_items(emb_items, forced_type="embedding"):
                            if entry["id"] not in seen:
                                seen.add(entry["id"])
                                out.append(entry)
                except Exception:
                    pass
            return out

    if kind == "ollama":
        root = _norm_url(base_url)[:-3] if _norm_url(base_url).endswith("/v1") else _norm_url(base_url)
        tags_resp = requests.get(f"{root}/api/tags", timeout=10)
        tags_resp.raise_for_status()
        return [
            {"id": str(m["name"]), "type": _infer_model_type(str(m["name"]))}
            for m in ((tags_resp.json() or {}).get("models") or [])
            if isinstance(m, dict) and m.get("name")
        ]

    try:
        err = resp.json()
        detail = err.get("error", {}).get("message") or err.get("detail") or ""
    except ValueError:
        detail = resp.text[:200]
    raise RuntimeError(f"HTTP {resp.status_code}{f': {detail}' if detail else ''}")


def _resolve_probe_target(
    provider_id: str | None = None, *, kind: str = "custom", base_url: str = "", api_key: str = ""
) -> tuple[str, str, str, dict[str, Any] | None]:
    if provider_id:
        store = _load()
        provider = (store.get("providers") or {}).get(provider_id)
        if not provider:
            raise KeyError(f"Unknown provider: {provider_id}")
        kind = str(provider.get("kind") or "custom")
        url = _norm_url(base_url or provider.get("base_url") or "")
        key = (api_key or "").strip() or _provider_api_key(provider)
        return kind, url, key, store
    preset = _preset(kind)
    return preset.kind, _norm_url(base_url or preset.base_url), api_key or (env_str(preset.env_key) if preset.env_key else ""), None


def test_provider_connection(
    provider_id: str | None = None, *, kind: str = "custom", base_url: str = "", api_key: str = ""
) -> dict[str, Any]:
    try:
        r_kind, url, key, _ = _resolve_probe_target(provider_id, kind=kind, base_url=base_url, api_key=api_key)
        preset = _preset(r_kind)
        if not url:
            return {"ok": False, "error": "Base URL is required."}
        if preset.requires_api_key and not key:
            return {"ok": False, "error": f"API key required for {preset.name}."}
        if r_kind == "openrouter":
            auth = requests.get(
                f"{url.rstrip('/')}/auth/key",
                headers={"Authorization": f"Bearer {key}"},
                timeout=15,
            )
            if auth.status_code in (401, 403):
                return {"ok": False, "error": f"Invalid or expired OpenRouter API key (HTTP {auth.status_code})."}
            auth.raise_for_status()
        return {"ok": True, "models_count": len(_fetch_models_payload(r_kind, url, key))}
    except Exception as error:
        return {"ok": False, "error": str(error)}


def discover_provider_models(provider_id: str) -> list[dict[str, Any]]:
    kind, url, key, store = _resolve_probe_target(provider_id)
    preset = _preset(kind)
    if not url:
        raise ValueError(f"Provider '{provider_id}' has no base_url configured.")
    if preset.requires_api_key and not key:
        raise RuntimeError(f"API key required for {preset.name}.")
    items = _fetch_models_payload(kind, url, key)
    reg_by_id = {m["model"]: m for m in (store or {}).get("models") or [] if m.get("provider_id") == provider_id}
    for item in items:
        reg = reg_by_id.get(item["id"])
        item.update({
            "registered": bool(reg),
            "type": reg["type"] if reg and reg.get("type") else item["type"],
            "provider_id": provider_id,
            "ref": make_model_ref(provider_id, item["id"]),
        })
    items.sort(key=lambda m: not m["registered"])
    return items
