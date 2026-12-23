<div align="center">

![SlimNotebookLM](docs/assets/banner.jpg)

[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph](https://img.shields.io/badge/Agent-LangGraph-10B981)](https://github.com/langchain-ai/langgraph)
[![Qdrant](https://img.shields.io/badge/Vector%20DB-Qdrant-DC244C)](https://qdrant.tech/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Local-First](https://img.shields.io/badge/Mode-Local--First-6366F1)](#quick-start)

**Local-first document intelligence RAG agent for PDF, DOCX, PPTX, HTML, Markdown, and TXT** — ask grounded questions with Vision & web search, write documents, and generate slide decks via Web UI, Floating Sidebar, or Rich CLI.

[Features](#features) · [Architecture](#architecture) · [Benchmarks](#benchmarks) · [Quick Start](#quick-start) · [Docs](#documentation)

</div>

---

## Features

![SlimNotebookLM Features](docs/assets/features.svg)

> **Supported out of the box:** `.pdf`, `.docx`, `.pptx`, `.html`/`.htm`, `.md`/`.markdown`, and `.txt` — configurable via `DOCINTEL_INGESTION__SUPPORTED_EXTENSIONS` (`pydantic-settings`). Optional Langfuse tracing becomes a no-op when keys are absent.

---

## Architecture

![SlimNotebookLM Architecture](docs/assets/architecture.svg)

> Deep dive: [Pipeline Architecture](docs/PIPELINE.md) · [Incremental Indexing](docs/INDEXING.md)

---

## Benchmarks

Evaluated on a **49-question gold set**:

| Retrieval (`vector`) | Answer Quality (LLM-as-Judge, n=49) |
| :--- | :--- |
| **98.0%** hit@5 · **100%** hit@10 · **0.881** MRR@10 (~1.1s) | **4.94** Faithfulness · **5.00** Relevance · **4.82** Citation Accuracy |

<details>
<summary><b>Detailed benchmark tables &amp; design decisions</b></summary>

### Retrieval Benchmark (49-question gold set)

| Retriever | hit@1 | recall@1 | hit@5 | recall@5 | hit@10 | MRR@10 | Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `vector` (dense) | **0.816** | **0.611** | **0.980** | **0.947** | **1.000** | **0.881** | ~1105 ms |
| `hybrid` (dense + BM25 RRF) | 0.755 | 0.587 | 0.939 | 0.865 | 1.000 | 0.848 | ~1094 ms |

### Answer-Level Evaluation (LLM-as-Judge, n=49)

| Criterion | Mean Score | Notes |
| --- | ---: | --- |
| `faithfulness` | **4.94** | Independent judge (`qwen/qwen3-30b-a3b-instruct-2507`) |
| `answer_relevance` | **5.00** | Separate from generation chain to avoid self-preference bias |
| `citation_accuracy` | **4.82** | Cached under `output/answer_eval/` |

### Design Decisions

- **Custom pipeline over heavy RAG frameworks** — explicit retrieval, chunking, and LangGraph orchestration preserve observability and predictable latency.
- **Cross-encoder reranking rejected** — `ms-marco-MiniLM-L-6-v2` and `bge-reranker-base` lowered MRR and hit@1/@5 because title/breadcrumb prefixes already make the bi-encoder strong.
- **Model-scoped embedding cache** — `embedding_cache` keys vectors by `(chunk_text_hash, model)` so switching embedding models never mixes vector spaces.

</details>

---

## Quick Start

**Requirements:** Python 3.13+, Node.js (one-time frontend build), and any OpenAI-compatible API key or local server (Ollama, LM Studio, vLLM). `web_search` works out of the box via DuckDuckGo (`TAVILY_API_KEY` optional).

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Build the frontend (one-time, or after UI changes)
cd frontend && npm install && npm run build && cd ..

# 3. Configure .env (or manage providers in the Web UI later)
cp .env.example .env

# 4. Ingest & index local documents
python -m app.ingestion.folder --root data/docs

# 5. Launch Web UI (http://127.0.0.1:8756), floating sidebar, OR Rich CLI
uvicorn app.server.main:app --port 8756
# python -m app.desktop.sidebar   # floating window (macOS/Linux: pip install -r requirements-desktop.txt)
# python -m app.reasoning.rag_graph
```

> Configure models and roles anytime in **Settings → Models & Providers** (`data/providers.json` with `.env` fallback). For embedded Qdrant, only one local process can hold `output/qdrant_db` (`python -m app.retrieval.store --stop` clears a stale lock, or set `QDRANT_URL`).

---

## Documentation

| Document | Focus |
| --- | --- |
| [Operational & Config Guide](docs/GUIDE.md) | Repo layout, `.env` & `DOCINTEL_*` settings, CLI/API usage, eval flags, production & roadmap |
| [Pipeline Architecture](docs/PIPELINE.md) | Stage-by-stage data transformations from file discovery to stub hydration & reasoning |
| [Incremental Indexing](docs/INDEXING.md) | Metadata-only scanner, SQLite state cache, debounced worker, and real-time folder watcher |
