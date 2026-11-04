"""Persistent background job tracking.

Uses a local SQLite file (results/jobs.sqlite), deliberately independent of the four research
databases so that job history and failures remain visible when any of them is down."""
from __future__ import annotations

import json
import sqlite3
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from config.settings import get_settings
from backend.core.logging_setup import get_logger

log = get_logger(__name__)
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ufi-job")
_LOCK = threading.Lock()


def _db() -> sqlite3.Connection:
    path = get_settings().resolved_results_root() / "jobs.sqlite"
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        job_id TEXT PRIMARY KEY, kind TEXT, params TEXT, status TEXT,
        created_at TEXT, started_at TEXT, finished_at TEXT, result TEXT, error TEXT, run_mode TEXT)""")
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _update(job_id: str, **fields: Any) -> None:
    with _LOCK:
        conn = _db()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE jobs SET {sets} WHERE job_id=?", (*fields.values(), job_id))
        conn.commit()
        conn.close()


def run_sync(kind: str, fn: Callable[..., Any], params: dict | None = None) -> dict:
    """Run and record a job in the foreground (used by CLI scripts)."""
    job_id = _create(kind, params or {})
    _execute(job_id, kind, fn, params or {})
    return get(job_id) or {}


def submit(kind: str, fn: Callable[..., Any], params: dict | None = None) -> str:
    """Run fn(**params) in the background; returns the job id immediately."""
    params = params or {}
    job_id = _create(kind, params)
    _EXECUTOR.submit(_execute, job_id, kind, fn, params)
    return job_id


def _create(kind: str, params: dict) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _LOCK:
        conn = _db()
        conn.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (job_id, kind, json.dumps(params, default=str), "queued", _now(), None, None, None, None,
                      get_settings().run_mode))
        conn.commit()
        conn.close()
    return job_id


def _execute(job_id: str, kind: str, fn: Callable[..., Any], params: dict) -> None:
    _update(job_id, status="running", started_at=_now())
    try:
        result = fn(**params)
        _update(job_id, status="succeeded", finished_at=_now(),
                result=json.dumps(result, default=str)[:500_000])
    except Exception as exc:  # recorded, never swallowed silently
        log.exception("job %s (%s) failed", job_id, kind)
        _update(job_id, status="failed", finished_at=_now(),
                error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-4000:]}")


def get(job_id: str) -> dict | None:
    conn = _db()
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    conn.close()
    return _decode(dict(row)) if row else None


def recent(limit: int = 50, kind: str | None = None) -> list[dict]:
    conn = _db()
    conn.row_factory = sqlite3.Row
    if kind:
        rows = conn.execute("SELECT * FROM jobs WHERE kind=? ORDER BY created_at DESC LIMIT ?",
                            (kind, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [_decode(dict(r)) for r in rows]


def last_success(kind: str) -> dict | None:
    conn = _db()
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM jobs WHERE kind=? AND status='succeeded' ORDER BY finished_at DESC LIMIT 1",
                       (kind,)).fetchone()
    conn.close()
    return _decode(dict(row)) if row else None


def _decode(row: dict) -> dict:
    for k in ("params", "result"):
        if row.get(k):
            try:
                row[k] = json.loads(row[k])
            except json.JSONDecodeError:
                pass
    return row
