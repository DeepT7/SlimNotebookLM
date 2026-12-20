# SlimNotebookLM — Operational & Configuration Guide

> Back to [README.md](../README.md) · See also [PIPELINE.md](PIPELINE.md) and [INDEXING.md](INDEXING.md).

This guide holds the full repository layout, environment & typed configuration reference, CLI/API usage, evaluation commands, production notes, and roadmap.

---

## Repository layout

```
.
├── app/
│   ├── core/
│   │   ├── config/            # typed settings (pydantic-settings), one file per group
│   │   ├── models.py          # TypedDicts for chunks, answer results, RAG state
│   │   ├── prompts/           # prompt templates (incl. tool prompts)
│   │   ├── providers.py       # multi-provider registry, discovery & role resolution
│   │   ├── sections.py        # section-tree helpers
│   │   └── tracing.py         # optional Langfuse helpers (no-op when disabled)
│   ├── ingestion/
│   │   ├── extract.py         # any supported file -> canonical Markdown -> blocks
│   │   ├── assets.py          # smart visual-asset extraction + filtering
│   │   ├── chunking.py        # blocks -> section-aware chunks
│   │   ├── identity.py        # stable file/chunk ids + content hashes
│   │   ├── raw_assets.py      # raw table/image store (stubs + pointer payloads)
│   │   ├── qdrant_index.py    # collection schema, embed+upsert, cache prune
│   │   ├── sync.py            # metadata-first incremental folder sync
│   │   └── folder.py          # CLI / public ingestion entry point
│   ├── indexing/
│   │   ├── scanner.py         # metadata-only folder scan
│   │   ├── metadata.py        # SQLite file-state cache (file hash/size/mtime)
│   │   ├── watcher.py         # real-time folder watcher (polling fallback)
│   │   ├── worker.py          # debounced background index queue
│   │   ├── pipeline.py        # watcher batch -> index writer
│   │   ├── manager.py         # per-scope watcher/indexer lifecycle
│   │   ├── maintenance.py     # per-scope prune (TTL, cleanup)
│   │   └── content.py         # on-demand raw file reads
│   ├── retrieval/
│   │   ├── embeddings.py      # provider-agnostic OpenAI-compatible embedding client (batch + retry + dim auto-detect)
│   │   ├── embedding_cache_store.py # SQLite embedding cache (text hash -> vector)
│   │   ├── store.py           # Qdrant client, per-model collections + lock (`--stop`)
│   │   └── retrieve.py        # dense_search + vector_search (RRF hybrid)
│   ├── reasoning/
│   │   ├── generation.py      # provider-agnostic LLM/vision client (retry + fallback)
│   │   ├── utility.py         # lightweight routing/condense model helper
│   │   ├── answer_nodes.py    # answer synthesis & bounded tool loop
│   │   └── rag_graph.py       # LangGraph pipeline + interactive Rich CLI
│   ├── capabilities/          # ask, router, sources, registry, tasks, document_writer, slide_generator
│   ├── evaluation/
│   │   ├── run_eval.py        # retrieval benchmark over the gold question set
│   │   └── answer_eval.py     # answer-level evaluation with an LLM-as-judge
│   └── server/                # FastAPI API (main, providers_routes, documents_routes, slides_routes) + static UI (app.js, providers_ui.js, documents_ui.js, slides_ui.js)
├── docs/
│   ├── GUIDE.md               # operational & configuration reference (this file)
│   ├── PIPELINE.md            # data flow & stage-by-stage transformations
│   ├── INDEXING.md            # incremental indexing, SQLite cache & watcher
│   └── PLAN_ASSISTANT.md      # local-first architecture & API-first design plan
├── data/
│   ├── docs/                  # source documents (PDF/DOCX/PPTX/HTML/MD/TXT)
│   ├── providers.json         # Web UI provider/model registry & role defaults (git-ignored)
│   ├── eval/questions.json    # hand-curated gold questions
│   └── index/                 # metadata.sqlite3 (file state + embedding cache), registry/, task_results/, assets/
├── output/                    # local Qdrant storage + evaluation reports
├── tests/
├── requirements.txt
└── .gitignore
```

---

## Requirements & Installation

- Python 3.13+
- A local Qdrant store (no server needed — the `qdrant-client` embedded path mode is used)
- API keys depending on the providers you enable

Install dependencies:

```bash
pip install -r requirements.txt
```

---

## Configuration

Copy `.env.example` to `.env` in the project root (`cp .env.example .env`). Providers, API keys, and role defaults can be managed either in the Web UI (**Settings → Models & Providers**, saved to `data/providers.json` with `.env` fallback) or via environment variables below:

| Variable | Purpose | Default |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | OpenRouter API key (cloud LLM/VLM/embedding) | — |
| `OPENAI_API_KEY` | OpenAI API key | — |
| `GEMINI_API_KEY` | Google Gemini OpenAI-compatible API key | — |
| `DEEPSEEK_API_KEY` | DeepSeek API key | — |
| `GROQ_API_KEY` | Groq API key | — |
| `LLM_BASE_URL` / `LLM_API_KEY` | Generic OpenAI-compatible override (Ollama, LM Studio, vLLM, custom) | — |
| `LLM_GENERATION_MODELS` / `LLM_UTILITY_MODELS` / `LLM_VISION_MODELS` | Comma-separated model override chains for each role | — |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` | Separate embedding endpoint/model override (auto-detects dim when omitted) | — |
| `OPENROUTER_EMBEDDING_MODEL` | Default embedding model on OpenRouter | `qwen/qwen3-embedding-8b` |
| `OPENROUTER_GENERATION_MODELS` | Default fallback chain on OpenRouter | `deepseek/deepseek-v4.1-flash-1017`, `qwen/qwen3.6-35b-a3b` |
| `WEB_SEARCH_PROVIDER` | Web search backend (`auto`: Tavily if key set, else DuckDuckGo) | `auto` |
| `TAVILY_API_KEY` | Optional Tavily API key to upgrade `web_search` from DuckDuckGo | — |
| `QDRANT_URL` | Optional standalone Qdrant server URL (empty uses embedded local Qdrant) | — |
| `LANGFUSE_PUBLIC_KEY` | Enables tracing when set (with secret key) | — |
| `LANGFUSE_SECRET_KEY` | Enables tracing when set (with public key) | — |
| `LANGFUSE_BASE_URL` | Langfuse host (self-hosted / cloud region) | SDK default |
| `LANGFUSE_TRACING_ENABLED` | Set to `false` to force tracing off | `true` |

> **Important:** Vector dimensions are auto-detected and Qdrant collections are namespaced per embedding model (`docs_local` is preserved for the default OpenRouter embedding model; other models use `docs_local__<slug>_<hash>`). Switching embedding models keeps existing indexes intact and prompts a sync for the new collection.

### Pipeline constants (`app/core/config/`)

Configuration is a typed, nested settings tree in `app/core/config/`
(`pydantic-settings`), split one file per subsystem. New code reads it directly:

```python
from app.core.config import settings
settings.retrieval.default_top_k
```

Every value can be overridden without touching code via the **`DOCINTEL_`**
environment or `.env`, nesting groups with a double underscore (`DOCINTEL_<GROUP>__<FIELD>`):

```bash
DOCINTEL_RETRIEVAL__DEFAULT_TOP_K=10 uvicorn app.server.main:app --port 8756
DOCINTEL_EMBEDDINGS__RETRYABLE_STATUS_CODES=429,500,503
```

Start the server from the repository root (module form uses dots, never slashes):

```bash
uvicorn app.server.main:app --port 8756    # or: python -m app.server.main
```

Key groups (see each file for the full list and defaults):

- `paths.py`: `data_dir`, `docs_dir`, `index_dir`, `state_path`
- `ingestion.py`: `chunk_target_chars` (1200), `chunk_max_chars` (1800),
  `index_version`, `upsert_batch_size`, `parse_max_workers` (4),
  `breadcrumb_max_depth`, plus asset filters (`asset_min_width`,
  `asset_max_aspect_ratio`, `asset_min_ink_ratio`, `asset_pdf_dpi`,
  `asset_office_min_display`, `asset_repeat_count`, ...)
- `embeddings.py`: `provider`, `model_name`, `openrouter_model`, `dim`,
  `embed_max_workers` (4), plus retry (`max_retries`, `base_delay`,
  `request_timeout`, ...)
- `store.py`: `qdrant_url`, `qdrant_path`, `collection` (`docs_local`),
  `hybrid_prefetch_limit`, `scroll_page_size`, ...
- `retrieval.py`: `default_top_k` (5), `ask_top_k` (8), `reference_penalty`, ...
- `generation.py`: model chains, retry/cooldown, token budgets (`MAX_TOKENS`),
  history windows
- `websearch.py`: `tavily_api_key`, `search_depth` (`basic`), `max_results` (5),
  `result_max_chars`, `timeout`
- `graph.py`: reasoning-graph caps and gates (`max_section_chunks`,
  `score_threshold`, `tool_loop_max_rounds`, ...)
- `capabilities.py`, `state.py`: card budgets, file-list cap, session limits

The old flat imports (`from app.core.config import DEFAULT_TOP_K`) still work
through a compatibility facade in `config/__init__.py`; prefer `settings.*`.

---

## Usage

Run every stage from the repository root so the `app` package imports resolve.

> **One process at a time (embedded Qdrant).** The vector store is embedded
> (`output/qdrant_db`) and keeps a file lock, so only **one** process may use it.
> Do not run the API server and a CLI/eval at the same time, and never start the
> server with `--reload`. Check who holds the lock with
> `python -m app.retrieval.store`, release it with
> `python -m app.retrieval.store --stop`, then retry. For genuine concurrent
> access, run a Qdrant server and set `QDRANT_URL` (embedded mode is bypassed).
>
> The single-process lock is enforced by `app/retrieval/store.py`; the error
> message names the holding pid.

### 1. Ingest and index

```bash
python -m app.ingestion.folder --root data/docs
```

Every supported file is converted to canonical Markdown first (MarkItDown for
`.docx` / `.pptx` / `.html` / `.txt`, pymupdf4llm for `.pdf`, read as-is for
`.md`), then parsed into ordered blocks and chunked. The sync is incremental:
metadata diffs and content hashes limit re-chunking/re-embedding to files that
really changed. Embeddings are cached in SQLite by chunk-text hash
(`embedding_cache` table in `data/index/metadata.sqlite3`), so a re-index only reads
back the vectors it needs instead of loading the whole cache into memory.

Use `--reset` to rebuild the collection from scratch. Cached embeddings that the
index no longer references are pruned automatically at the end of a sync, once the
cache has grown past `live_points * 1.5 + 200` rows.

Visual assets are extracted automatically for each changed PDF/DOCX/PPTX and
stored under `data/index/assets/<file_id>/`. To run only that stage:

```bash
python -m app.ingestion.assets --root data/docs
```

### 2. Ask questions (CLI, Web UI & API)

```bash
python -m app.reasoning.rag_graph        # interactive Rich CLI
```

The CLI renders the answer as Markdown and prints a source table with title,
section, and URL. It keeps **conversation history**, so follow-up questions work:
each `followup`-intent turn is condensed into a standalone query before retrieval,
and when that rewrite changes the query the CLI prints it as `↳ Standalone query:`.

| Command | Effect |
| --- | --- |
| `exit` / `quit` / `:q` | Leave the CLI |
| `:reset` / `reset` / `clear` | Clear conversation history and start a new topic |
| `:web` | Toggle web search (DuckDuckGo by default, Tavily when `TAVILY_API_KEY` is set) on/off |
| `:think` | Toggle thinking mode (model reasoning) on/off |

#### Answer options (`allow_external` & `thinking`)

Two per-question options are exposed on every surface; both default to **off**:

| Option | API field | Effect |
| --- | --- | --- |
| **Web search** | `allow_external` | Lets the answer model call `web_search` (DuckDuckGo by default; Tavily when `TAVILY_API_KEY` is set) when the documents are not enough. Off keeps answers strictly local. |
| **Think** | `thinking` | Lets the answer model reason before answering. Slower and more expensive, but better on multi-step/comparison questions. Router/condense helpers stay non-thinking. |

In the web UI, two mode chips (**Web search**, **Think**) sit in the composer bar
left of the send arrow. Each lights up when active, and the choice is remembered
in `localStorage` and sent with each request:

```bash
curl -X POST http://127.0.0.1:8756/api/ask \
  -H 'Content-Type: application/json' \
  -d '{"query":"compare the two papers","allow_external":true,"thinking":true}'
```

Thinking mode uses the larger `answer_thinking` / `no_context_thinking` token
budgets (see `app/core/config/generation.py`), because hidden reasoning tokens
count against the completion.

### 3. Write Documents & Create Slides (Web UI & API)

Click **Write Doc** in the Web UI header to open the NotebookLM-style document writer: pick a language (`English` / `Vietnamese`), adjust sources, enter your prompt, and optionally expand **Advanced** for presets, **Auto-fill from docs**, metadata, and the editable key/value fields table. After generation, edit the draft live in **Split / Edit / Preview**, insert extracted figures from `data/index` via **Insert Image**, and export as **`.docx`** or **`.md`**.

API endpoints:
- `GET /api/documents/presets` — list built-in document brief presets (`custom` default)
- `POST /api/documents/autofill` — extract brief metadata and custom fields from selected sources
- `POST /api/documents/generate` — generate grounded editable Markdown (including `Available Source Images` references)
- `GET /api/documents/images?paths=...` — list extracted figures from `data/index` for selected sources
- `GET /api/documents/image/{image_id}` — serve a validated extracted figure file
- `POST /api/documents/export` — render `.docx` (`python-docx`, with tables & embedded images) or `.md`

Click **Create Slides** in the Web UI header to generate a grounded 16:9 slide deck using built-in code-defined themes (`Clean Light`, `Modern Dark`, `Corporate Blue`, `Warm Minimal`) — no external `.pptx` template files required. Preview slides with embedded `data/index` figures, speaker notes, and live theme switching before downloading as **`.pptx`** (`python-pptx`).

Slides API endpoints:
- `GET /api/slides/themes` — list built-in code-defined slide themes
- `POST /api/slides/generate` — generate grounded structured slide deck JSON (with `image_id` validation & speaker notes)
- `POST /api/slides/export` — render 16:9 `.pptx` (`python-pptx`) across 7 layouts (`title`, `section`, `bullets`, `two_column`, `image_right`, `table`, `key_takeaways`)

Provider management API (`/api/providers`):
- `GET /api/providers`, `POST /api/providers`, `DELETE /api/providers/{provider_id}`
- `POST /api/providers/test`, `POST /api/providers/{provider_id}/discover`
- `POST /api/providers/models`, `DELETE /api/providers/models?ref=...`, `POST /api/providers/defaults`

### 4. Benchmark retrieval

```bash
python -m app.evaluation.run_eval --retriever all --k 1 3 5 10
```

Useful flags:

| Flag | Effect |
| --- | --- |
| `--retriever {vector,hybrid,all}` | Which retriever(s) to score |
| `--k 1 3 5 10` | Cutoffs to evaluate |
| `--limit N` | Run only the first N questions (writes a `_limitN` report) |
| `--no-cache` | Ignore `output/eval_cache.json` and re-retrieve |
| `--delay SECONDS` | Sleep between uncached questions to avoid rate limits |
| `--no-resolve-gold` | Use the hard-coded `chunk_ids` instead of resolving by section |

Gold labels are defined by *(url, section_heading)* and re-pointed at the current
corpus on every run, so chunker changes do not silently invalidate the benchmark.

### 5. Evaluate answer quality

```bash
python -m app.evaluation.answer_eval              # generate answers + judge (cached)
python -m app.evaluation.answer_eval --judge-only # score only, reuse cached answers
python -m app.evaluation.answer_eval --no-cache   # regenerate answers and judgements
```

Answers and judgements are cached under `output/answer_eval/`, so re-runs only fill in
missing entries. The aggregated report is written to `output/answer_eval/report.json`.

---

## RAG Graph & Retrieval Details

`app/reasoning/rag_graph.py` compiles this LangGraph state machine (`classify → chat | (condense) → retrieve → answer`):

| Node | Role |
| --- | --- |
| `classify` | Routes to `chat`, `followup` or `question` |
| `condense` | Rewrites a follow-up into a standalone query using `chat_history` (no-op without history) |
| `retrieve` | `vector_search` over Qdrant (dense + sparse BM25 fused by RRF), top-k, then drops chunks below `SCORE_THRESHOLD`; explicit `Table N` hits are always kept |
| `answer` | Generates the answer, with a bounded tool loop over `read_section`/`list_sections`, `read_page`, `read_raw_table`, `list_images`/`inspect_image`, `get_document_insight`, plus `web_search` when `allow_external` |

Every node is wrapped in an optional Langfuse span; when tracing is off the helpers
are no-ops.

- `dense_search(query, top_k)` — pure semantic search via Qdrant `query_points`.
- `vector_search(query, top_k)` — native hybrid: dense + sparse BM25 prefetch fused
  with Qdrant RRF inside one query. The dense cosine is fetched separately to keep a
  calibrated `semantic_score` for the relevance gate. The `retrieve` node calls this.

### Notes

- Ingestion is scoped to one local folder. Standalone spreadsheets `.xlsx` /
  `.csv` / `.tsv`, images and source-code files are skipped by the scanner.
- Web search defaults to `auto` mode: uses Tavily when `TAVILY_API_KEY` is set, otherwise zero-config DuckDuckGo HTML search via `requests` + `BeautifulSoup` when `allow_external` is on.
- Files in `data/` and `output/` are derived artifacts and safe to regenerate by
  re-running the pipeline stages in order.

---

## Production considerations

This repository runs as a single local process. Moving it to a company-style
deployment changes scale and managed services, not the core patterns:

| Area | Here | At scale |
| --- | --- | --- |
| Serving | interactive CLI + FastAPI | FastAPI + async + streaming (SSE) |
| Vector DB | embedded Qdrant (local file) | managed (Pinecone / Weaviate / pgvector) |
| Orchestration | one process | Docker + Kubernetes / ECS |
| Config & secrets | `.env` | Vault / cloud secrets manager |
| Caching | SQLite embedding + eval cache | Redis for retrieval + embeddings |
| Observability | Langfuse | OpenTelemetry + Prometheus / Grafana |
| CI/CD | manual | pipeline with an eval quality gate |
| Scale | single instance | autoscaling + load balancer |

The patterns used here (containerisation-friendly config, 12-factor env vars, traced
nodes, incremental indexing) transfer directly; the differences are scale, managed
services, and governance.

---

## Roadmap

- [x] **Serving layer** — FastAPI Web UI & API (`/api/ask`, `/api/sync`, `/api/tree`, `/api/file`)
- [x] **Multi-provider model manager** — OpenAI-compatible provider config, discovery, role defaults & per-model Qdrant collections (`/api/providers/*`)
- [x] **Document writer & DOCX export** — NotebookLM-style brief, editable Markdown/preview, tables & embedded `data/index` images (`/api/documents/*`)
- [x] **Slide deck generator & PPTX export** — structured JSON decks, built-in themes, embedded `data/index` figures, speaker notes & 16:9 `.pptx` export (`/api/slides/*`)
- [x] **Answer-level evaluation** — faithfulness, groundedness, citation accuracy; LLM-as-judge
- [x] **Agentic retrieval** — slim `classify → (condense) → retrieve → answer` graph with a deterministic score gate and a `web_search` tool
- [ ] **CI quality gate** — pytest + eval thresholds to block regressions
- [ ] **Production hardening** — Redis cache, rate limiting, guardrails / prompt-injection defence
- [ ] **Web-source ingestion** — crawl/import web pages on top of the local-folder pipeline
