# SlimNotebookLM — Getting Started & Operations Guide

> Back to [README.md](../README.md) · See also [PIPELINE.md](PIPELINE.md) and [INDEXING.md](INDEXING.md).

SlimNotebookLM is a local-first RAG agent for querying PDF, DOCX, PPTX, HTML, Markdown, and text files through a FastAPI Web UI or an interactive Rich CLI. This guide covers installation, configuration, running the app, and key operational commands.

---

## Requirements & Installation

- **Python 3.13+**
- **Embedded Qdrant** — included via `qdrant-client` (no external vector DB server required)
- **At least one OpenAI-compatible provider** — a cloud API key (OpenRouter, OpenAI, Gemini, DeepSeek, Groq) or a local endpoint (Ollama, LM Studio, vLLM)

```bash
pip install -r requirements.txt
cp .env.example .env
```

---

## Configuration

Providers, API keys, and role defaults can be managed either in the Web UI (**Settings → Models & Providers**, saved to `data/providers.json` with `.env` fallback) or via `.env`:

| Variable | Purpose | Default |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | OpenRouter API key (cloud LLM/VLM/embedding) | — |
| `OPENAI_API_KEY` | OpenAI API key | — |
| `GEMINI_API_KEY` | Google Gemini OpenAI-compatible API key | — |
| `DEEPSEEK_API_KEY` | DeepSeek API key | — |
| `GROQ_API_KEY` | Groq API key | — |
| `LLM_BASE_URL` / `LLM_API_KEY` | Generic OpenAI-compatible override (Ollama, LM Studio, vLLM, custom) | — |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` | Separate embedding endpoint/model override (auto-detects dimension) | — |
| `TAVILY_API_KEY` | Optional Tavily key to upgrade `web_search` from DuckDuckGo | — |
| `QDRANT_URL` | Optional standalone Qdrant server URL (empty uses embedded local store) | — |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_BASE_URL` / `LANGFUSE_TRACING_ENABLED` | Optional Langfuse tracing (no-op when disabled or keys omitted) | — |

Any typed pipeline setting under `app/core/config/` can also be overridden with `DOCINTEL_<GROUP>__<FIELD>` environment variables (for example, `DOCINTEL_RETRIEVAL__DEFAULT_TOP_K=10`). Qdrant collections are namespaced per embedding model (`docs_local` for the default OpenRouter model, `docs_local__<slug>_<hash>` for others), so switching embedding models preserves existing indexes.

---

## How to Run

Run all commands from the repository root so `app` package imports resolve.

> **One process at a time (embedded Qdrant).** Embedded mode (`output/qdrant_db`) holds a single-process file lock. Do not run the Web UI server and a CLI/eval command at the same time, and never start the server with `--reload`. Check who holds the lock with `python -m app.retrieval.store`, release a stale lock with `python -m app.retrieval.store --stop`, or set `QDRANT_URL` to use a standalone Qdrant server for concurrent access.

### Web UI & API

```bash
uvicorn app.server.main:app --port 8756    # or: python -m app.server.main
```

Open `http://127.0.0.1:8756` in your browser.

### Interactive Rich CLI

```bash
python -m app.reasoning.rag_graph
```

---

## Important Operations

### 1. Ingest & Index Documents

```bash
python -m app.ingestion.folder --root data/docs            # incremental sync
python -m app.ingestion.folder --root data/docs --reset    # rebuild collection from scratch
python -m app.ingestion.assets --root data/docs            # extract visual assets only
```

Syncing is incremental via metadata diffs, content hashes, and a SQLite embedding cache (`data/index/metadata.sqlite3`), so unchanged files and chunks are skipped. Extracted figures are saved under `data/index/assets/<file_id>/`.

### 2. Ask Questions (Web UI, CLI & API)

In the interactive CLI, conversation history is preserved for follow-up questions:

| Command | Effect |
| --- | --- |
| `exit` / `quit` / `:q` | Exit the CLI |
| `:reset` / `reset` / `clear` | Clear conversation history |
| `:web` | Toggle web search (DuckDuckGo by default, Tavily if `TAVILY_API_KEY` is set) |
| `:think` | Toggle thinking mode (slower, deeper reasoning) |

Both options default to **off** and are available in the Web UI composer (**Web search**, **Think**) and on `POST /api/ask` as `allow_external` and `thinking`:

```bash
curl -X POST http://127.0.0.1:8756/api/ask \
  -H 'Content-Type: application/json' \
  -d '{"query":"compare the two papers","allow_external":true,"thinking":true}'
```

### 3. Write Docs & Create Slides

- **Write Doc** (Web UI header): Generate grounded, editable Markdown from selected sources (with optional **Advanced** presets, **Auto-fill from docs**, and inserted extracted images from `data/index`), then export as **`.docx`** or **`.md`**.
- **Create Slides** (Web UI header): Generate a structured 16:9 slide deck with built-in themes (`Clean Light`, `Modern Dark`, `Corporate Blue`, `Warm Minimal`), embedded figures, and speaker notes, then download as **`.pptx`**.

### 4. Evaluation

```bash
python -m app.evaluation.run_eval --retriever all --k 1 3 5 10   # retrieval benchmark
python -m app.evaluation.answer_eval                             # answer eval + LLM judge (cached)
python -m app.evaluation.answer_eval --judge-only                # rescore cached answers only
python -m app.evaluation.answer_eval --no-cache                  # regenerate answers & judgements
```

Reports and caches are saved under `output/` (`output/eval_cache.json` and `output/answer_eval/report.json`).

### 5. Lock & Reset Tips

- Derived artifacts under `data/index/` and `output/` are safe to delete and regenerate by re-running ingestion (and evaluation, if needed).
