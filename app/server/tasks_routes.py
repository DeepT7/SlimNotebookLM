"""Document registry (cards) and prompt-driven task routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import jobs
from app.capabilities.tasks import (
    delete_user_task as cap_delete_user_task,
    get_task as cap_get_task,
    get_task_result as cap_get_task_result,
    list_task_results as cap_list_task_results,
    list_tasks as cap_list_tasks,
    run_task as cap_run_task,
    save_user_task as cap_save_user_task,
)
from app.server.common import resolve_scope

router = APIRouter(tags=["tasks"])


class TaskCreateRequest(BaseModel):
    id: str
    name: str
    prompt: str
    description: str = ""
    map_prompt: str = ""
    reduce_prompt: str = ""


class TaskRunRequest(BaseModel):
    task_id: str
    path: str
    scope: Optional[str] = None
    force: bool = False
    async_run: bool = False


# Prompt-driven Tasks (Transformation-as-data)
# NOTE: keep /results and /run registered before /{task_id}.
@router.get("/api/tasks")
def task_list() -> list[dict]:
    return cap_list_tasks()


@router.post("/api/tasks")
def task_save(request: TaskCreateRequest) -> dict:
    try:
        return cap_save_user_task(
            task_id=request.id,
            name=request.name,
            prompt=request.prompt,
            description=request.description,
            map_prompt=request.map_prompt,
            reduce_prompt=request.reduce_prompt,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/tasks/results")
def task_results(
    path: str = "",
    scope: Optional[str] = None,
    task_id: Optional[str] = None,
) -> dict | list[dict]:
    resolved = resolve_scope(scope)
    if not resolved or not path:
        raise HTTPException(status_code=400, detail="scope and path are required")
    if task_id:
        found = cap_get_task_result(resolved, path, task_id)
        if found is None:
            raise HTTPException(status_code=404, detail="no cached result for this task")
        return found
    return cap_list_task_results(resolved, path)


@router.post("/api/tasks/run")
def task_run(request: TaskRunRequest) -> dict:
    scope = resolve_scope(request.scope)
    if not scope or not request.path:
        raise HTTPException(status_code=400, detail="scope and path are required")
    if cap_get_task(request.task_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown task: {request.task_id}")
    if request.async_run:
        job_id = jobs.submit(
            f"task:{request.task_id}",
            cap_run_task,
            scope,
            request.path,
            request.task_id,
            request.force,
        )
        return {"job_id": job_id, "status": "queued"}
    result = cap_run_task(scope, request.path, request.task_id, force=request.force)
    if "error" in result:
        code = result.get("code")
        status = 404 if code in ("file_not_found", "task_not_found") else 400
        raise HTTPException(status_code=status, detail=result["error"])
    return result


@router.get("/api/tasks/{task_id}")
def task_detail(task_id: str) -> dict:
    found = cap_get_task(task_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"unknown task: {task_id}")
    return found


@router.delete("/api/tasks/{task_id}")
def task_delete(task_id: str) -> dict:
    try:
        deleted = cap_delete_user_task(task_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"user task not found: {task_id}")
    return {"deleted": True, "id": task_id}
