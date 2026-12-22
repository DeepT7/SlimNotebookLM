# SlimNotebookLM

A local-first document intelligence RAG agent for **PDF, DOCX, PPTX, HTML, Markdown, and text** files. It normalizes every document into canonical Markdown, indexes context-rich chunks and lightweight asset stubs into an embedded Qdrant store, and answers questions through a LangGraph agent via a **FastAPI Web UI** or **Rich CLI**.

---

## Architecture

```mermaid
flowchart LR
    subgraph Offline["Offline Incremental Indexing"]
        D["Local Docs<br/>PDF · DOCX · PPTX · HTML · MD · TXT"] --> E["Canonical Markdown<br/>+ Smart Asset Filter"]
        E --> C["Section-Aware Chunks<br/>+ Raw Table/Image Stubs"]
        C --> I["SQLite Cache +<br/>Qdrant (Dense + BM25)"]
    end

    subgraph Online["Online LangGraph Agent"]
        Q["Question + History"] --> CL["classify"]
        CL -- "chat" --> R["Direct Reply"]
        CL -- "followup" --> CO["condense"]
        CO --> RT["Hybrid RRF +<br/>Cosine Score Gate"]
        CL -- "question" --> RT
        RT --> AN["Answer + Tool Loop<br/>sections · pages · tables · images · insights · web_search"]
    end

    I -. "docs_local" .-> RT
```

---

## Key Strengths & Engineering Improvements

- **Canonical-Markdown Ingestion & Raw-Asset Stubs**
  - Converts `.pdf` page-by-page (`pymupdf4llm`), `.docx`/`.pptx`/`.html`/`.txt` (`MarkItDown`), and `.md` into one shared block representation preserving PDF page numbers, PPTX slide numbers, headings, and tables.
  - Every chunk carries title + breadcrumbs + section heading; tables stay atomic with captions. Heavy table bodies and filtered visual assets live on disk under `data/index/assets/` as lightweight stubs hydrated on demand rather than bloating vector payloads.
- **High-Throughput Incremental Indexing**
  - Metadata-only folder scans (`rel_path`, `size`, `mtime_ns`) + SHA-256 hash confirmation ensure unchanged files are skipped and only modified files are re-chunked.
  - Model-scoped SQLite `embedding_cache` avoids re-embedding unchanged chunks, paired with parallel CPU parsing (`ProcessPoolExecutor`), concurrent pooled embedding batches, progressive smallest-first commits with live SSE job progress, and a real-time folder watcher (with polling fallback).
- **Agentic LangGraph Reasoning & Deterministic Gate**
  - Slim `classify → (condense) → retrieve → answer` state machine: follow-up turns are rewritten into standalone queries only when needed, while a deterministic cosine score gate drops weak chunks with zero extra LLM grading latency.
  - Bounded tool loop empowers the answer model to inspect `read_section` / `list_sections`, `read_page`, `read_raw_table`, `list_images` / `inspect_image`, `get_document_insight`, and zero-config `web_search` (DuckDuckGo by default, automatically upgrading to Tavily when `TAVILY_API_KEY` is set).
- **Multi-Surface, Multi-Provider & Document Authoring**
  - One shared core powers both the FastAPI Web UI (with `Web search` and `Think` chips) and the interactive Rich CLI.
  - **Multi-Provider Model Manager (Web UI + `.env`):** OpenAI-compatible support for OpenRouter, OpenAI, Gemini, DeepSeek, Groq, Ollama, LM Studio, vLLM, and custom endpoints; discover/register models and assign `Generation`, `Utility`, `Vision`, and `Embedding` roles in **Settings → Models & Providers** (persisted in `data/providers.json` with `.env` fallback).
  - **Per-Embedding-Model Qdrant Collections:** Auto-detects vector dimensions and namespaces collections per embedding model (preserving legacy `docs_local` indexes) so switching embedding models never loses data.
  - **NotebookLM-Style Document Writer (`Write Doc`):** Minimal language/source/prompt brief with collapsible **Advanced** presets, **Auto-fill from docs**, editable Metadata & Key Fields table, live Split/Edit/Preview Markdown editor, `.docx` / `.md` export, and embedded extracted images from `data/index`.
  - **Slide Deck Generator (`Create Slides`):** Minimal NotebookLM-style brief (language, sources, prompt, collapsible **Advanced** theme/slide-count/audience/speaker-notes options) generating structured JSON decks grounded in selected sources + extracted `data/index` images, with live 16:9 visual preview, theme switching (`Clean Light`, `Modern Dark`, `Corporate Blue`, `Warm Minimal`), and deterministic `.pptx` export (`python-pptx`).
  - Typed `pydantic-settings` configuration (`app/core/config/`) supports `DOCINTEL_<GROUP>__<FIELD>` overrides; optional Langfuse spans become no-ops when keys are absent.

---

## Benchmarks & Design Decisions

### Retrieval Benchmark (49-question gold set)

| Retriever | hit@1 | recall@1 | hit@5 | recall@5 | hit@10 | MRR@10 | Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `vector` (dense) | **0.816** | **0.611** | **0.980** | **0.947** | **1.000** | **0.881** | ~1105 ms |
| `hybrid` (dense + BM25 RRF) | 0.755 | 0.587 | 0.939 | 0.865 | 1.000 | 0.848 | ~1094 ms |

### Answer-Level Evaluation (LLM-as-Judge, n=49)

| Criterion | Mean Score | Notes |
| --- | ---: | --- |
| `faithfulness` | **4.94** | Evaluated by an independent judge (`qwen/qwen3-30b-a3b-instruct-2507`) |
| `answer_relevance` | **5.00** | Separate from the generation chain to avoid self-preference bias |
| `citation_accuracy` | **4.82** | Cached under `output/answer_eval/` |

### What We Tested & Decided

- **Custom pipeline over heavy RAG frameworks** — explicit retrieval, chunking, and LangGraph orchestration preserve full observability and predictable latency.
- **Cross-encoder reranking tried and rejected** — benchmarking `ms-marco-MiniLM-L-6-v2` and `bge-reranker-base` over 20 candidates *lowered* MRR and hit@1/@5 (because title/breadcrumb prefixes already make the bi-encoder strong, and cross-encoders promoted near-miss sibling chunks). Removed based on measured results.
- **Model-scoped embedding cache** — `embedding_cache` keys vectors by `(chunk_text_hash, model)` so switching `OPENROUTER_EMBEDDING_MODEL` cleanly triggers re-embedding instead of mixing vector spaces.

---

## Quick Start

**Requirements:** Python 3.13+, Node.js (for first-time frontend build), and any OpenAI-compatible provider — a cloud API key (OpenRouter, OpenAI, Gemini, DeepSeek, Groq) or a local server (Ollama, LM Studio, vLLM). `web_search` works out of the box via DuckDuckGo (`TAVILY_API_KEY` is optional).

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Build the frontend (one-time, or after UI changes)
cd frontend && npm install && npm run build && cd ..

# 3. Configure .env (fill in whichever provider(s) you use — or configure in Web UI)
cp .env.example .env

# 4. Ingest & index local documents
python -m app.ingestion.folder --root data/docs

# 5. Launch Web UI (http://127.0.0.1:8756), floating sidebar, OR interactive Rich CLI
uvicorn app.server.main:app --port 8756
# python -m app.desktop.sidebar   # floating companion window (Win/WSL2 native; macOS/Linux: pip install -r requirements-desktop.txt)
# python -m app.reasoning.rag_graph
```

Once the Web UI is running, you can add/edit providers, discover models, and assign `Generation`, `Utility`, `Vision`, and `Embedding` roles directly under **Settings → Models & Providers**.

> **Note (embedded Qdrant):** Only one local process can hold the `output/qdrant_db` lock at a time (use `python -m app.retrieval.store --stop` to release a stale lock, or set `QDRANT_URL` for a standalone Qdrant server).

---

## Documentation

| Document | Focus |
| --- | --- |
| [Operational & Config Guide](docs/GUIDE.md) | Full repo layout, `.env` & `DOCINTEL_*` settings, CLI/API usage, eval flags, production & roadmap |
| [Pipeline Architecture](docs/PIPELINE.md) | Stage-by-stage data transformations from file discovery to stub hydration & reasoning |
| [Incremental Indexing](docs/INDEXING.md) | Metadata-only scanner, SQLite state cache, debounced worker, and real-time folder watcher |
| [Assistant Design Plan](docs/PLAN_ASSISTANT.md) | Local-first, API-first architecture and conceptual model |
