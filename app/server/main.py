"""HTTP surface for the whole system (API-first)."""

import mimetypes
import sys
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app import app_state, jobs
from app.indexing.manager import get_manager
from app.server.ask_routes import router as ask_router
from app.server.common import sync_scope
from app.server.conversations_routes import router as conversations_router
from app.server.documents_routes import router as documents_router
from app.server.files_routes import router as files_router
from app.server.providers_routes import router as providers_router
from app.server.slides_routes import router as slides_router
from app.server.tasks_routes import router as tasks_router
from app.server.workspace_routes import router as workspace_router

mimetypes.add_type("text/javascript", ".mjs")

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start the background indexer/watcher for the remembered folder."""
    manager = get_manager()
    try:
        from app.indexing.maintenance import run_auto_prune

        stats = run_auto_prune()
        if stats.get("pruned") or stats.get("orphans"):
            print(f"maintenance: {stats}")
    except Exception as error:
        print(f"warning: maintenance failed: {error}")

    scope = app_state.get_scope()
    if scope:
        try:
            manager.start(scope)
        except Exception as error:  # a bad saved folder must not block the API
            print(f"warning: could not start file watcher: {error}")
        jobs.submit_with_progress(f"sync:{scope}", sync_scope, scope)
    try:
        yield
    finally:
        manager.shutdown()


app = FastAPI(title="SlimNotebookLM", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
for _router in (
    workspace_router,
    files_router,
    ask_router,
    conversations_router,
    tasks_router,
    providers_router,
    documents_router,
    slides_router,
):
    app.include_router(_router)


@app.get("/", response_class=FileResponse)
def index() -> Response:
    dist_index = STATIC_DIR / "dist" / "index.html"
    if not dist_index.is_file():
        return Response(
            "Frontend not built. Run: cd frontend && npm install && npm run build",
            status_code=503,
            media_type="text/plain",
        )
    return FileResponse(dist_index)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8756)
