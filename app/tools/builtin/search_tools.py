"""External web search (auto: Tavily -> DuckDuckGo) plus the ``web_search`` tool."""

from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup
import requests
from pydantic import BaseModel, Field

from app.core.config import WEB_SEARCH_TOOL_MAX_CHARS, settings
from app.tools.base import ToolContext
from app.tools.registry import register_tool

_WEB = settings.web_search

_MISSING_KEY = "Web search is unavailable: set TAVILY_API_KEY."
_DDG_HTML_URL = "https://html.duckduckgo.com/html/"
_DDG_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
# Keep serialized JSON safely under max_output_chars so registry._truncate never
# cuts mid-JSON and breaks downstream citation parsing.
_MAX_OUTPUT_CHARS = WEB_SEARCH_TOOL_MAX_CHARS


class WebSearchArgs(BaseModel):
    """Arguments for ``web_search``."""

    query: str = Field(description="Search query for the public web.")
    max_results: int = Field(
        default=5, ge=1, le=5, description="Number of results to return (1-5)."
    )


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "…"


def _env_or(name: str, fallback: str) -> str:
    val = os.getenv(name)
    return (val if val is not None else fallback).strip()


def _err(message: str) -> dict:
    return {"ok": False, "results": [], "error": message}


def _normalize_results(raw_items: list[dict], limit: int) -> dict:
    results: list[dict] = []
    for item in raw_items:
        url = str(item.get("url") or item.get("href") or "").strip()
        if not url:
            continue
        snippet = str(item.get("content") or item.get("body") or item.get("snippet") or "")
        results.append(
            {
                "title": str(item.get("title") or url).strip(),
                "url": url,
                "content": _truncate(snippet, _WEB.result_max_chars),
            }
        )
        if len(results) >= limit:
            break
    return {"ok": True, "results": results, "error": ""} if results else _err("Web search returned no results.")


def _search_tavily(query: str, limit: int, api_key: str) -> dict:
    if not api_key:
        return _err(_MISSING_KEY)
    payload = {
        "api_key": api_key,
        "query": query,
        "search_depth": _WEB.search_depth,
        "max_results": limit,
        "include_answer": False,
        "include_raw_content": False,
    }
    try:
        response = requests.post(_WEB.tavily_url, json=payload, timeout=_WEB.timeout)
        response.raise_for_status()
        body = response.json()
    except requests.RequestException as error:
        return _err(f"Web search request failed: {error}")
    except ValueError as error:
        return _err(f"Web search returned invalid JSON: {error}")
    return _normalize_results(body.get("results") or [], limit)


def _unwrap_ddg_url(href: str) -> str:
    url = (href or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlparse(url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return url


def _search_duckduckgo(query: str, limit: int) -> dict:
    try:
        response = requests.post(
            _DDG_HTML_URL,
            data={"q": query},
            headers=_DDG_HEADERS,
            timeout=_WEB.timeout,
        )
        response.raise_for_status()
    except requests.RequestException as error:
        return _err(f"DuckDuckGo search failed: {error}")

    soup = BeautifulSoup(response.text, "lxml")
    items: list[dict] = []
    for block in soup.select(".result"):
        link = block.select_one(".result__a")
        if not link:
            continue
        url = _unwrap_ddg_url(str(link.get("href") or ""))
        if not url:
            continue
        snippet_el = block.select_one(".result__snippet")
        items.append(
            {
                "title": link.get_text(" ", strip=True) or url,
                "url": url,
                "content": snippet_el.get_text(" ", strip=True) if snippet_el else "",
            }
        )
    return _normalize_results(items, limit)


def web_search(query: str, max_results: int | None = None) -> dict:
    """Query the configured web search provider and return ``{"ok", "results", "error"}``."""
    query = (query or "").strip()
    if not query:
        return _err("Query must not be empty.")

    limit = min(int(max_results or _WEB.max_results), _WEB.max_results)
    mode = (_env_or("WEB_SEARCH_PROVIDER", _WEB.provider) or "auto").lower()
    tavily_key = _env_or("TAVILY_API_KEY", _WEB.tavily_api_key)

    if mode == "auto":
        mode = "tavily" if tavily_key else "duckduckgo"

    if mode == "tavily":
        return _search_tavily(query, limit, tavily_key)
    if mode == "duckduckgo":
        return _search_duckduckgo(query, limit)
    return _err(f"Unknown web search provider: '{mode}'.")


def tavily_search(query: str, max_results: int | None = None) -> dict:
    """Backward-compatible alias for ``web_search``."""
    return web_search(query, max_results=max_results)


def _fit_json_budget(outcome: dict, max_chars: int = _MAX_OUTPUT_CHARS) -> dict:
    """Shrink result snippets or drop trailing results so JSON stays within ``max_chars``."""
    rendered = json.dumps(outcome, ensure_ascii=False, default=str)
    if len(rendered) <= max_chars or not outcome.get("ok"):
        return outcome

    results = [dict(item) for item in (outcome.get("results") or [])]
    while results:
        candidate = {**outcome, "results": results}
        rendered = json.dumps(candidate, ensure_ascii=False, default=str)
        excess = len(rendered) - max_chars
        if excess <= 0:
            return candidate
        # Trim the longest content snippet first so all URLs stay preserved when possible.
        longest = max(range(len(results)), key=lambda i: len(str(results[i].get("content") or "")))
        content = str(results[longest].get("content") or "")
        if content:
            new_limit = max(0, len(content) - max(excess, 64))
            results[longest]["content"] = _truncate(content, new_limit) if new_limit else ""
        else:
            results.pop()
    return {**outcome, "results": []}


@register_tool(
    "web_search",
    description=(
        "Search the public web when the local documents do not directly answer "
        "the question (including definitions, technical concepts, or current facts). "
        "Returns JSON with ok, error, and a results list of titled snippets and "
        "source URLs."
    ),
    args_schema=WebSearchArgs,
    max_output_chars=_MAX_OUTPUT_CHARS,
)
def web_search_handler(args: WebSearchArgs, ctx: ToolContext) -> dict:
    """Handler for the registered ``web_search`` tool."""
    outcome = tavily_search(args.query, args.max_results)
    return _fit_json_budget(outcome)
