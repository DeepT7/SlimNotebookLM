"""Provider-agnostic OpenAI-compatible LLM & vision access with cooldown/backoff."""

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import requests

from app.core import providers
from app.core.config import (
    CHARS_PER_TOKEN,
    CONTEXT_RESERVE_TOKENS,
    DEFAULT_CONTEXT_WINDOW,
    GENERATION_BACKOFF_BASE,
    GENERATION_EMPTY_RETRY_DELAY,
    GENERATION_MAX_RETRIES,
    GENERATION_TIMEOUT,
    MODEL_COOLDOWN_SECONDS,
    OPENROUTER_CONTEXT_WINDOWS,
    OPENROUTER_GENERATION_MODELS,
    OPENROUTER_VISION_MODELS,
    RETRYABLE_STATUS_CODES,
    settings,
)
from app.core.providers import ResolvedEndpoint, split_model_ref

logger = logging.getLogger(__name__)
_MODEL_COOLDOWN: dict[str, float] = {}
COOLDOWN_SECONDS = MODEL_COOLDOWN_SECONDS
_INITIAL_GENERATION_MODELS = OPENROUTER_GENERATION_MODELS
_INITIAL_VISION_MODELS = OPENROUTER_VISION_MODELS
_TOOL_UNSUPPORTED_STATUS = {400, 404, 405, 422, 501}


def _default_models(current: list[str], initial: list[str], role: str) -> list[str]:
    if current is not initial:
        return list(current)
    return providers.get_role_models(role) or list(current)


def context_window(model: str) -> int:
    """Input+output context size for one model id (default when unknown)."""
    if ctx := providers.get_model_context_window(model):
        return int(ctx)
    _, bare = split_model_ref(model)
    return int(OPENROUTER_CONTEXT_WINDOWS.get(bare, OPENROUTER_CONTEXT_WINDOWS.get(model, DEFAULT_CONTEXT_WINDOW)))


def min_context_window(models: list[str] | None = None) -> int:
    """Smallest window across a fallback chain."""
    chain = list(models) if models is not None else _default_models(OPENROUTER_GENERATION_MODELS, _INITIAL_GENERATION_MODELS, "generation")
    return min((context_window(m) for m in chain), default=int(DEFAULT_CONTEXT_WINDOW))


def prompt_char_budget(
    max_tokens: int,
    models: list[str] | None = None,
    *,
    reserve_tokens: int = CONTEXT_RESERVE_TOKENS,
) -> int:
    """Input character budget given ``max_tokens`` output."""
    usable = min_context_window(models) - int(max_tokens) - int(reserve_tokens)
    return max(0, usable) * CHARS_PER_TOKEN


def _cooldown_key(ep: ResolvedEndpoint) -> str:
    return ep.raw_ref or ep.model


def _ready_endpoints(endpoints: list[ResolvedEndpoint]) -> list[ResolvedEndpoint]:
    now = time.time()
    ready = [
        ep for ep in endpoints
        if _MODEL_COOLDOWN.get(_cooldown_key(ep), 0.0) <= now and _MODEL_COOLDOWN.get(ep.model, 0.0) <= now
    ]
    return ready or list(endpoints)


def _cooldown(model_key: str) -> None:
    _MODEL_COOLDOWN[model_key] = time.time() + COOLDOWN_SECONDS


def _auth_headers(api_key: str) -> dict[str, str]:
    return {"Content-Type": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})}


def _openrouter_extra(ep: ResolvedEndpoint, *, thinking: bool = False, require_params: bool = True) -> dict[str, Any]:
    if not ep.is_openrouter:
        return {}
    prov: dict[str, Any] = {"allow_fallbacks": True}
    if require_params:
        prov["require_parameters"] = True
    return {"provider": prov, "reasoning": {"enabled": bool(thinking)}}


def _missing_key_msg(ep: ResolvedEndpoint) -> str:
    if ep.provider_id == "openrouter" or ep.kind == "openrouter":
        return "Set OPENROUTER_API_KEY to use the OpenRouter provider."
    return f"API key required for provider '{ep.provider_id}'."


def _resolve_chain(
    models: list[str] | None, *, role: str, default_provider_id: str | None = None
) -> list[ResolvedEndpoint]:
    if models is not None:
        chain = list(models)
    elif role == "vision":
        chain = _default_models(OPENROUTER_VISION_MODELS, _INITIAL_VISION_MODELS, "vision")
    else:
        chain = _default_models(OPENROUTER_GENERATION_MODELS, _INITIAL_GENERATION_MODELS, "generation")
    return [providers.resolve_endpoint(m, default_provider_id=default_provider_id) for m in chain if str(m).strip()]


def _post_endpoints(
    endpoints: list[ResolvedEndpoint],
    build_payload,
    parse_body,
    *,
    timeout: float,
    max_retries: int,
    label: str,
    raise_on_http_error: bool = False,
    break_statuses: set[int] | frozenset[int] = frozenset(),
) -> tuple[Any | None, str]:
    """Try ``endpoints`` in order with retry/backoff/cooldown; return ``(result, last_error)``."""
    last_error = "no models configured"
    for ep in endpoints:
        if ep.requires_api_key and not ep.api_key:
            last_error = _missing_key_msg(ep)
            logger.warning("%s: skipping %s (%s)", label, ep.raw_ref, last_error)
            continue

        model, cd_key = ep.model, _cooldown_key(ep)
        url, headers, payload = f"{ep.base_url.rstrip('/')}/chat/completions", _auth_headers(ep.api_key), build_payload(ep)

        for attempt in range(max_retries):
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)

            if response.status_code in break_statuses:
                last_error = f"{model}: HTTP {response.status_code} (tools unsupported)"
                logger.warning("%s: %s rejected tools (%s)", label, model, last_error)
                break

            if response.status_code in RETRYABLE_STATUS_CODES:
                last_error = f"{model}: HTTP {response.status_code}"
                if attempt == max_retries - 1:
                    _cooldown(cd_key)
                    logger.warning("%s: %s failed (%s), cooling down %ss", label, cd_key, last_error, COOLDOWN_SECONDS)
                    break
                retry_after = response.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else GENERATION_BACKOFF_BASE * (2**attempt)
                logger.warning("%s: %s retry %d/%d after %.0fs (HTTP %s)", label, cd_key, attempt + 1, max_retries, delay, response.status_code)
                time.sleep(delay)
                continue

            if response.status_code >= 400:
                if raise_on_http_error:
                    response.raise_for_status()
                last_error = f"{model}: HTTP {response.status_code}"
                break

            try:
                body = response.json()
            except ValueError as error:
                last_error = f"{model}: invalid JSON response ({error})"
                break

            if (parsed := parse_body(body, model)) is not None:
                return parsed, ""

            last_error = f"{model}: empty content"
            if attempt < max_retries - 1:
                time.sleep(GENERATION_EMPTY_RETRY_DELAY)
                continue
            _cooldown(cd_key)
            break

    return None, last_error


def _run_generate(
    prompt: str,
    *,
    models: list[str] | None,
    max_retries: int,
    max_tokens: int,
    system: str | None,
    thinking: bool,
    default_provider_id: str | None = None,
) -> str:
    endpoints = _resolve_chain(models, role="generation", default_provider_id=default_provider_id)
    if endpoints and all(ep.requires_api_key and not ep.api_key for ep in endpoints):
        raise RuntimeError(_missing_key_msg(endpoints[0]))

    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]

    def parse_body(body: dict, model: str) -> str | None:
        choice = (body.get("choices") or [{}])[0]
        if content := (choice.get("message", {}).get("content") or "").strip():
            prov = body.get("provider")
            logger.info("generate: used model %s%s", body.get("model", model), f" (provider={prov})" if prov else "")
            return content
        logger.warning("generate: %s empty (finish=%s, usage=%s)", model, choice.get("finish_reason"), body.get("usage"))
        return None

    result, last_error = _post_endpoints(
        _ready_endpoints(endpoints),
        lambda ep: {"model": ep.model, "messages": messages, "max_tokens": max_tokens, **_openrouter_extra(ep, thinking=thinking)},
        parse_body,
        timeout=GENERATION_TIMEOUT,
        max_retries=max_retries,
        label="generate",
        raise_on_http_error=True,
    )
    if result is None:
        raise RuntimeError(f"generate failed for all models: {last_error}")
    return result


def _generate_openrouter(
    prompt: str,
    models: list[str] | None = None,
    max_retries: int = GENERATION_MAX_RETRIES,
    max_tokens: int = 4096,
    system: str | None = None,
    thinking: bool = False,
) -> str:
    return _run_generate(
        prompt,
        models=list(models) if models is not None else list(OPENROUTER_GENERATION_MODELS),
        max_retries=max_retries,
        max_tokens=max_tokens,
        system=system,
        thinking=thinking,
        default_provider_id="openrouter",
    )


def _generate(
    prompt: str,
    models: list[str] | None = None,
    max_tokens: int = 4096,
    system: str | None = None,
    thinking: bool = False,
) -> str:
    """Send a raw prompt to the configured LLM provider chain."""
    return _run_generate(
        prompt, models=models, max_retries=GENERATION_MAX_RETRIES, max_tokens=max_tokens, system=system, thinking=thinking
    )


def resolve_generation_models(preferred: str | None) -> list[str] | None:
    """Order default generation models with ``preferred`` first, or ``None`` for auto."""
    choice = (preferred or "").strip()
    if not choice or choice.lower() == "auto":
        return None
    defaults = _default_models(OPENROUTER_GENERATION_MODELS, _INITIAL_GENERATION_MODELS, "generation")
    return [choice, *[m for m in defaults if m != choice]]


@dataclass
class ToolLoopStats:
    """Cross-round counters for one ``answer_node`` tool loop."""

    text_tool_calls: int = 0


def _text_tool_call(content: str) -> bool:
    """True when a round put a tool call in ``content`` instead of ``tool_calls``."""
    text = (content or "").strip()
    if not text:
        return False
    low = text.lower()
    if any(tok in low for tok in ("<tool_call>", "<tool_calls", "tool_use", "invoke name=")):
        return True
    fenced = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    if fenced.startswith("{"):
        try:
            parsed = json.loads(fenced)
            return isinstance(parsed, dict) and ("tool_calls" in parsed or "tool" in parsed)
        except ValueError:
            return False
    return False


def _run_tools(
    messages: list[dict],
    tools: list[dict],
    *,
    models: list[str] | None,
    max_retries: int,
    max_tokens: int,
    thinking: bool,
    tool_choice: str | None,
    default_provider_id: str | None = None,
) -> dict:
    endpoints = _resolve_chain(models, role="generation", default_provider_id=default_provider_id)
    if endpoints and all(ep.requires_api_key and not ep.api_key for ep in endpoints):
        return {"ok": False, "content": "", "tool_calls": [], "error": _missing_key_msg(endpoints[0])}

    def parse_body(body: dict, model: str) -> dict | None:
        msg = ((body.get("choices") or [{}])[0]).get("message") or {}
        content = (msg.get("content") or "").strip()
        calls = [c for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
        if not content and not calls:
            return None
        return {"ok": True, "content": content, "tool_calls": calls, "model": body.get("model", model)}

    result, last_error = _post_endpoints(
        _ready_endpoints(endpoints),
        lambda ep: {
            "model": ep.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "tools": tools,
            "tool_choice": tool_choice or "auto",
            **_openrouter_extra(ep, thinking=thinking),
        },
        parse_body,
        timeout=GENERATION_TIMEOUT,
        max_retries=max_retries,
        label="generate_with_tools",
        break_statuses=_TOOL_UNSUPPORTED_STATUS,
    )
    return result if result is not None else {"ok": False, "content": "", "tool_calls": [], "error": f"generate_with_tools failed: {last_error}"}


def _generate_with_tools_openrouter(
    messages: list[dict],
    tools: list[dict],
    *,
    models: list[str] | None = None,
    max_retries: int = GENERATION_MAX_RETRIES,
    max_tokens: int = 4096,
    thinking: bool = False,
    tool_choice: str | None = None,
) -> dict:
    return _run_tools(
        messages,
        tools,
        models=list(models) if models is not None else list(OPENROUTER_GENERATION_MODELS),
        max_retries=max_retries,
        max_tokens=max_tokens,
        thinking=thinking,
        tool_choice=tool_choice,
        default_provider_id="openrouter",
    )


def _generate_with_tools(
    messages: list[dict],
    tools: list[dict],
    *,
    models: list[str] | None = None,
    max_tokens: int = 4096,
    thinking: bool = False,
    tool_choice: str | None = None,
) -> dict:
    """Run one LLM round that may emit ``tool_calls``; callers fall back on ``ok=False``."""
    if not tools:
        return {"ok": False, "content": "", "tool_calls": [], "error": "no tools advertised"}
    return _run_tools(
        messages, tools, models=models, max_retries=GENERATION_MAX_RETRIES, max_tokens=max_tokens, thinking=thinking, tool_choice=tool_choice
    )


def _vision_payload(prompt: str, image_data_url: str, model: str, max_tokens: int, *, endpoint: ResolvedEndpoint | None = None) -> dict:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": image_data_url}}]}],
        "max_tokens": max_tokens,
    }
    if endpoint is None or endpoint.is_openrouter:
        payload.update({"provider": {"allow_fallbacks": True}, "reasoning": {"enabled": False}})
    return payload


def _image_content_text(body: dict) -> str:
    content = (((body.get("choices") or [{}])[0]).get("message") or {}).get("content")
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text").strip()
    return str(content or "").strip()


def _describe_image(
    image_data_url: str,
    prompt: str,
    *,
    models: list[str] | None = None,
    max_tokens: int | None = None,
) -> str:
    """Read one image with a vision model; raises ``RuntimeError`` if all models fail."""
    endpoints = _ready_endpoints(_resolve_chain(models, role="vision"))
    if not endpoints:
        raise RuntimeError("No vision models configured (settings.images.vision_models).")
    if all(ep.requires_api_key and not ep.api_key for ep in endpoints):
        raise RuntimeError(_missing_key_msg(endpoints[0]))

    budget = int(max_tokens if max_tokens is not None else settings.images.vision_max_tokens)

    def parse_body(body: dict, model: str) -> str | None:
        if text := _image_content_text(body):
            logger.info("describe_image: used model %s", body.get("model", model))
            return text
        return None

    text, last_error = _post_endpoints(
        endpoints,
        lambda ep: _vision_payload(prompt, image_data_url, ep.model, budget, endpoint=ep),
        parse_body,
        timeout=settings.images.vision_timeout,
        max_retries=GENERATION_MAX_RETRIES,
        label="describe_image",
    )
    if text is None:
        raise RuntimeError(f"describe_image failed for all models: {last_error}")
    return text
