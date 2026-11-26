# -*- coding: utf-8 -*-
"""Unified Persistent Task Store for AriaDM.

Shared across CLI and Daemon Server.
Provides atomic persistence to ~/.cache/ariadm/tasks.json.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from cli import paths
from cli.util import categorize_file

try:  # POSIX only; Windows falls back to the in-process lock.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

_lock = threading.RLock()
DAEMON_URL = "http://127.0.0.1:8899"
# Runtime-only keys (e.g. the live subprocess handle) must never be persisted.
_TRANSIENT_KEYS = {"proc"}
_ACTIVE_STATUSES = {"downloading", "starting", "pending", "queued", "resolving"}
_DEFAULT_MAX_TASKS = 500
_MIN_MAX_TASKS = 50
_MAX_MAX_TASKS = 10000


def get_max_tasks() -> int:
    raw = os.environ.get("ARIADM_MAX_TASKS", "").strip()
    if not raw:
        return _DEFAULT_MAX_TASKS
    try:
        val = int(raw)
    except ValueError:
        return _DEFAULT_MAX_TASKS
    return max(_MIN_MAX_TASKS, min(_MAX_MAX_TASKS, val))


def sanitize_task_data(data: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy containing only JSON-safe, non-transient fields."""
    clean: dict[str, Any] = {}
    if not isinstance(data, dict):
        return clean
    for k, v in data.items():
        if k in _TRANSIENT_KEYS:
            continue
        if _json_safe(v):
            clean[k] = v
    return clean


def apply_retention(tasks: dict[str, dict[str, Any]], max_tasks: int | None = None) -> dict[str, dict[str, Any]]:
    """Trim oldest terminal tasks if total exceeds max_tasks; never drop active tasks."""
    limit = get_max_tasks() if max_tasks is None else max(_MIN_MAX_TASKS, min(_MAX_MAX_TASKS, int(max_tasks)))
    if len(tasks) <= limit:
        return tasks

    terminal_ids = [
        tid for tid, t in tasks.items()
        if str(t.get("status", "")).lower() not in _ACTIVE_STATUSES
    ]
    terminal_ids.sort(
        key=lambda tid: float(tasks[tid].get("updated_at") or tasks[tid].get("created_at") or 0.0)
    )
    excess = len(tasks) - limit
    for tid in terminal_ids[:excess]:
        tasks.pop(tid, None)
    return tasks


def _json_safe(value: Any) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


def _store_file() -> Path:
    return paths.ensure_dir(paths.cache_dir()) / "tasks.json"


@contextmanager
def _mutation_lock():
    """Serialise whole read-modify-write cycles across threads and processes.

    Without this, two concurrent progress updates each load the same snapshot
    and the later save silently drops the other task's update.
    """
    with _lock:
        if fcntl is None:
            yield
            return
        lock_path = _store_file().with_suffix(".lock")
        try:
            handle = open(lock_path, "w")
        except OSError:
            yield
            return
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            finally:
                handle.close()


def load_tasks() -> dict[str, dict[str, Any]]:
    target = _store_file()
    if not target.exists():
        return {}
    with _lock:
        try:
            raw = target.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
            elif isinstance(data, list):
                return {t["id"]: t for t in data if "id" in t}
        except Exception:
            return {}
    return {}


def save_tasks(tasks: dict[str, dict[str, Any]]) -> None:
    target = _store_file()
    tmp = target.with_suffix(".tmp")
    with _lock:
        try:
            tmp.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
            paths.chmod_private(tmp)
            os.replace(tmp, target)
            paths.chmod_private(target)
        except (OSError, TypeError, ValueError):
            pass


def upsert_task(task_id: str, data: dict[str, Any], *, notify_daemon: bool = False) -> dict[str, Any]:
    with _mutation_lock():
        tasks = load_tasks()
        existing = tasks.get(task_id, {})
        now = time.time()

        merged = {
            "id": task_id,
            "url": data.get("url", existing.get("url", "")),
            "title": data.get("title", existing.get("title", "Download")),
            "filename": data.get("filename", existing.get("filename", "")),
            "file_path": data.get("file_path", existing.get("file_path", "")),
            "progress": float(data.get("progress", existing.get("progress", 0.0))),
            "size": str(data.get("size", existing.get("size", "--"))),
            "speed": str(data.get("speed", existing.get("speed", "--"))),
            "eta": str(data.get("eta", existing.get("eta", "--"))),
            "status": str(data.get("status", existing.get("status", "pending"))),
            "kind": data.get("kind", existing.get("kind", categorize_file(data.get("url", "")))),
            "engine": data.get("engine", existing.get("engine", "aria2c")),
            "created_at": existing.get("created_at", now),
            "updated_at": now,
        }
        # Allow passing extra custom fields, but never persist runtime handles.
        for k, v in data.items():
            if k in merged or k in _TRANSIENT_KEYS:
                continue
            if _json_safe(v):
                merged[k] = v

        tasks[task_id] = merged
        apply_retention(tasks)
        save_tasks(tasks)

    if notify_daemon:
        notify_daemon_sync(merged)

    return merged


def get_task(task_id: str) -> dict[str, Any] | None:
    return load_tasks().get(task_id)


def delete_task(task_id: str, *, notify_daemon: bool = False) -> bool:
    with _mutation_lock():
        tasks = load_tasks()
        if task_id not in tasks:
            return False
        del tasks[task_id]
        save_tasks(tasks)
    if notify_daemon:
        try:
            req = urllib.request.Request(
                f"{DAEMON_URL}/api/delete_task",
                data=json.dumps({"task_id": task_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=0.5)
        except Exception:
            pass
    return True


def clear_completed_tasks() -> int:
    with _mutation_lock():
        tasks = load_tasks()
        before = len(tasks)
        remaining = {
            tid: t for tid, t in tasks.items()
            if t.get("status") not in ("completed", "done", "error", "cancelled")
        }
        save_tasks(remaining)
        return before - len(remaining)


def notify_daemon_sync(task_data: dict[str, Any]) -> None:
    """Fire-and-forget sync to local daemon server for real-time GUI update."""
    def _send():
        try:
            req = urllib.request.Request(
                f"{DAEMON_URL}/api/sync_task",
                data=json.dumps(task_data, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=0.6):
                pass
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()
