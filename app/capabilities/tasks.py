"""Capability: Tasks -- prompt-driven document transformations (Transformation-as-data)."""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from app.capabilities.sources import file_chunks as _file_chunks
from app.core.config import CACHE_HASH_LEN, INDEX_DIR, MAX_TOKENS
from app.core.scope import normalize_root
from app.ingestion.folder import file_hash
from app.reasoning.generation import _generate, prompt_char_budget

BUILTIN_TASKS_DIR = Path(__file__).resolve().parents[1] / "core" / "tasks"
USER_TASKS_DIR = INDEX_DIR / "tasks"
TASK_RESULTS_DIR = INDEX_DIR / "task_results"
TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def validate_task_id(task_id: str) -> str:
    """Validate and return ``task_id`` or raise ``ValueError``."""
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise ValueError(
            "invalid task id: must match ^[a-z0-9][a-z0-9_-]{0,63}$"
        )
    return task_id


def _prompt_hash(task: dict) -> str:
    """Short SHA-256 digest covering all prompt fields of a task."""
    payload = "\x00".join(
        [
            str(task.get("prompt") or ""),
            str(task.get("map_prompt") or ""),
            str(task.get("reduce_prompt") or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _normalize_task_payload(raw: dict) -> dict | None:
    """Normalize and validate one raw task JSON dict; return None if invalid."""
    if not isinstance(raw, dict):
        return None
    task_id = raw.get("id")
    name = raw.get("name")
    prompt = raw.get("prompt")
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    return {
        "id": task_id,
        "name": name.strip(),
        "description": str(raw.get("description") or "").strip(),
        "prompt": prompt.strip(),
        "map_prompt": str(raw.get("map_prompt") or "").strip(),
        "reduce_prompt": str(raw.get("reduce_prompt") or "").strip(),
    }


def _load_task_dir(directory: Path) -> dict[str, dict]:
    """Load all valid ``*.json`` task definitions from ``directory``."""
    if not directory.exists():
        return {}
    loaded: dict[str, dict] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        task = _normalize_task_payload(raw)
        if task is not None:
            loaded[task["id"]] = task
    return loaded


def list_tasks() -> list[dict]:
    """List built-in and user tasks (user tasks with matching id override built-ins)."""
    builtins = _load_task_dir(BUILTIN_TASKS_DIR)
    users = _load_task_dir(USER_TASKS_DIR)

    merged: dict[str, dict] = {}
    for task_id, task in builtins.items():
        merged[task_id] = {
            **task,
            "source": "builtin",
            "overrides_builtin": False,
            "prompt_hash": _prompt_hash(task),
        }
    for task_id, task in users.items():
        merged[task_id] = {
            **task,
            "source": "user",
            "overrides_builtin": task_id in builtins,
            "prompt_hash": _prompt_hash(task),
        }

    return [merged[tid] for tid in sorted(merged)]


def get_task(task_id: str) -> dict | None:
    """Return one task definition by id, or ``None`` if invalid or missing."""
    try:
        validate_task_id(task_id)
    except ValueError:
        return None
    for task in list_tasks():
        if task["id"] == task_id:
            return task
    return None


def save_user_task(
    task_id: str,
    name: str,
    prompt: str,
    description: str = "",
    map_prompt: str = "",
    reduce_prompt: str = "",
) -> dict:
    """Persist a user-defined (or overriding) task template to ``USER_TASKS_DIR``."""
    validate_task_id(task_id)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("task name must be a non-empty string")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("task prompt must be a non-empty string")

    record = {
        "id": task_id,
        "name": name.strip(),
        "description": str(description or "").strip(),
        "prompt": prompt.strip(),
        "map_prompt": str(map_prompt or "").strip(),
        "reduce_prompt": str(reduce_prompt or "").strip(),
    }
    USER_TASKS_DIR.mkdir(parents=True, exist_ok=True)
    target = USER_TASKS_DIR / f"{task_id}.json"
    target.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return get_task(task_id) or {**record, "source": "user", "overrides_builtin": False, "prompt_hash": _prompt_hash(record)}


def delete_user_task(task_id: str) -> bool:
    """Delete a user task by id (built-in templates are never modified)."""
    validate_task_id(task_id)
    target = USER_TASKS_DIR / f"{task_id}.json"
    if not target.exists():
        return False
    target.unlink(missing_ok=True)
    return True


def _render_instruction(template: str, title: str) -> str:
    """Safely substitute ``{title}`` without failing on unrelated braces."""
    return template.replace("{title}", title)


def _build_single_prompt(task: dict, title: str, text: str) -> str:
    instruction = _render_instruction(task["prompt"], title)
    return f"{instruction}\n\nTitle: {title}\n\nDocument:\n{text}"


def _build_map_prompt(task: dict, title: str, text: str) -> str:
    if task.get("map_prompt"):
        instruction = _render_instruction(task["map_prompt"], title)
    else:
        base = _render_instruction(task["prompt"], title)
        instruction = (
            f"Apply the following task to this section of \"{title}\". "
            f"Keep only substantive, grounded material relevant to the task.\n\n"
            f"Task:\n{base}"
        )
    return f"{instruction}\n\nTitle: {title}\n\nSection:\n{text}"


def _build_reduce_prompt(task: dict, title: str, partials: list[str]) -> str:
    joined = "\n\n".join(f"- {part.strip()}" for part in partials if part.strip())
    if task.get("reduce_prompt"):
        instruction = _render_instruction(task["reduce_prompt"], title)
    else:
        base = _render_instruction(task["prompt"], title)
        instruction = (
            f"Merge the partial section outputs below into one coherent, deduplicated "
            f"Markdown result for \"{title}\" that fulfills the task.\n\n"
            f"Task:\n{base}"
        )
    return f"{instruction}\n\nTitle: {title}\n\nSection outputs:\n{joined}"


def _group(texts: list[str], max_chars: int) -> list[str]:
    """Pack successive texts into groups of at most ``max_chars`` characters."""
    groups: list[str] = []
    current = ""
    for text in texts:
        candidate = f"{current}\n\n{text}".strip() if current else text
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            groups.append(current)
        current = text
    if current:
        groups.append(current)
    return groups


def _compose_task(task: dict, title: str, chunks: list[dict]) -> str:
    """Run a task in one pass when it fits, or map-reduce over grouped chunks."""
    full_text = "\n\n".join(chunk.get("text", "") for chunk in chunks)
    single_budget = prompt_char_budget(MAX_TOKENS["insight_single"])
    if len(full_text) <= single_budget:
        return _generate(
            _build_single_prompt(task, title, full_text),
            max_tokens=MAX_TOKENS["insight_single"],
        )

    map_budget = prompt_char_budget(MAX_TOKENS["insight_map"])
    groups = _group([chunk.get("text", "") for chunk in chunks], map_budget)
    partials = [
        _generate(
            _build_map_prompt(task, title, group),
            max_tokens=MAX_TOKENS["insight_map"],
        )
        for group in groups
    ]
    return _generate(
        _build_reduce_prompt(task, title, partials),
        max_tokens=MAX_TOKENS["insight_reduce"],
    )


def _doc_cache_prefix(root: str, rel_path: str) -> str:
    root_key = hashlib.md5(root.encode("utf-8")).hexdigest()[:CACHE_HASH_LEN]
    file_key = hashlib.md5(rel_path.encode("utf-8")).hexdigest()[:CACHE_HASH_LEN]
    return f"{root_key}_{file_key}"


def _result_cache_path(root: str, rel_path: str, task_id: str) -> Path:
    prefix = _doc_cache_prefix(root, rel_path)
    return TASK_RESULTS_DIR / f"{prefix}_{task_id}.json"


def _load_result_cache(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None


def _save_result_cache(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def _is_stale(record: dict, abs_path: Path, current_file_hash: str | None) -> bool:
    if not abs_path.exists() or current_file_hash is None:
        return True
    if record.get("file_hash") != current_file_hash:
        return True
    task = get_task(str(record.get("task_id") or ""))
    if task is None or record.get("prompt_hash") != task.get("prompt_hash"):
        return True
    return False


def run_task(scope: str, rel_path: str, task_id: str, force: bool = False) -> dict:
    """Execute a prompt-configured task on one document, with hash-based caching."""
    task = get_task(task_id)
    if task is None:
        return {"error": f"unknown task: {task_id}", "code": "task_not_found"}

    root = normalize_root(scope)
    abs_path = Path(root) / rel_path
    if not abs_path.exists():
        return {"error": f"file not found: {rel_path}", "code": "file_not_found"}

    current_hash = file_hash(abs_path)
    prompt_digest = task["prompt_hash"]
    cache_path = _result_cache_path(root, rel_path, task_id)
    cached = _load_result_cache(cache_path)
    if (
        cached
        and cached.get("file_hash") == current_hash
        and cached.get("prompt_hash") == prompt_digest
        and not force
    ):
        return {**cached, "cached": True}

    chunks = _file_chunks(root, rel_path)
    if not chunks:
        return {
            "error": "no indexed chunks for this file",
            "code": "no_chunks",
            "path": rel_path,
        }

    title = Path(rel_path).stem
    output = _compose_task(task, title, chunks)
    record = {
        "task_id": task["id"],
        "task_name": task["name"],
        "path": rel_path,
        "title": title,
        "file_hash": current_hash,
        "prompt_hash": prompt_digest,
        "output": output,
        "chunks": len(chunks),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_result_cache(cache_path, record)
    return {**record, "cached": False}


def get_task_result(scope: str, rel_path: str, task_id: str) -> dict | None:
    """Return one cached task result with ``stale`` status (no LLM call)."""
    try:
        validate_task_id(task_id)
    except ValueError:
        return None

    root = normalize_root(scope)
    cached = _load_result_cache(_result_cache_path(root, rel_path, task_id))
    if not cached:
        return None
    abs_path = Path(root) / rel_path
    current_hash = file_hash(abs_path) if abs_path.exists() else None
    return {**cached, "stale": _is_stale(cached, abs_path, current_hash)}


def list_task_results(scope: str, rel_path: str) -> list[dict]:
    """List all cached task results for one document, sorted by ``task_id``."""
    if not TASK_RESULTS_DIR.exists():
        return []
    root = normalize_root(scope)
    prefix = _doc_cache_prefix(root, rel_path)
    abs_path = Path(root) / rel_path
    current_hash = file_hash(abs_path) if abs_path.exists() else None

    results: list[dict] = []
    for path in sorted(TASK_RESULTS_DIR.glob(f"{prefix}_*.json")):
        cached = _load_result_cache(path)
        if not cached:
            continue
        results.append({**cached, "stale": _is_stale(cached, abs_path, current_hash)})
    results.sort(key=lambda item: str(item.get("task_id") or ""))
    return results


def remove_task_results(scope: str, rel_path: str, task_id: str | None = None) -> int:
    """Delete one or all cached task results for one document; return removed count."""
    root = normalize_root(scope)
    if task_id is not None:
        validate_task_id(task_id)
        path = _result_cache_path(root, rel_path, task_id)
        if not path.exists():
            return 0
        path.unlink(missing_ok=True)
        return 1

    if not TASK_RESULTS_DIR.exists():
        return 0
    prefix = _doc_cache_prefix(root, rel_path)
    removed = 0
    for path in TASK_RESULTS_DIR.glob(f"{prefix}_*.json"):
        path.unlink(missing_ok=True)
        removed += 1
    return removed
