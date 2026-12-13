"""Tiny in-process background job registry (threads + a dict, no persistence)."""

import threading
import time
import uuid

from app.core.config import MAX_JOBS

_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def _prune_finished_locked(max_jobs: int | None = None) -> None:
    """Drop the oldest finished jobs when ``_jobs`` exceeds ``max_jobs`` (active jobs stay)."""
    limit = MAX_JOBS if max_jobs is None else max_jobs
    excess = len(_jobs) - max(0, limit)
    if excess <= 0:
        return
    finished = [
        (jid, job.get("finished_at") or job.get("created_at") or 0.0)
        for jid, job in _jobs.items()
        if job.get("status") in ("done", "error")
    ]
    if not finished:
        return
    finished.sort(key=lambda item: item[1])
    for jid, _ in finished[:excess]:
        _jobs.pop(jid, None)


def update_progress(job_id: str, **progress) -> None:
    """Record the latest progress snapshot on a running job."""
    with _lock:
        if job_id in _jobs:
            _jobs[job_id]["progress"] = dict(progress)


def _enqueue(name: str, runner) -> str:
    """Create a job entry and start ``runner(job_id)`` in a daemon thread."""
    job_id = uuid.uuid4().hex
    with _lock:
        _jobs[job_id] = {
            "id": job_id,
            "name": name,
            "status": "queued",
            "created_at": time.time(),
        }
        _prune_finished_locked()

    def run() -> None:
        with _lock:
            _jobs[job_id]["status"] = "running"
            _jobs[job_id]["started_at"] = time.time()
        try:
            result = runner(job_id)
            with _lock:
                _jobs[job_id].update(status="done", result=result)
        except Exception as error:  # keep the failure visible to the caller
            with _lock:
                _jobs[job_id].update(status="error", error=str(error))
        finally:
            with _lock:
                _jobs[job_id]["finished_at"] = time.time()
                _prune_finished_locked()

    threading.Thread(target=run, daemon=True).start()
    return job_id


def submit(name: str, fn, *args, **kwargs) -> str:
    """Run ``fn(*args, **kwargs)`` in a thread; return the job id at once."""
    return _enqueue(name, lambda _job_id: fn(*args, **kwargs))


def submit_with_progress(name: str, fn, *args, **kwargs) -> str:
    """Run ``fn(*args, on_progress=..., **kwargs)`` and expose progress via ``get``."""
    return _enqueue(
        name,
        lambda job_id: fn(
            *args,
            on_progress=lambda **progress: update_progress(job_id, **progress),
            **kwargs,
        ),
    )


def _copy_job(job: dict) -> dict:
    copy = dict(job)
    if "progress" in copy and isinstance(copy["progress"], dict):
        copy["progress"] = dict(copy["progress"])
    return copy


def get(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return _copy_job(job) if job else None


def list_jobs() -> list[dict]:
    with _lock:
        return [_copy_job(j) for j in _jobs.values()]