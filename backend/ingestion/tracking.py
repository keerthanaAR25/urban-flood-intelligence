"""Run tracking, record accounting and dead-letter logging shared by all ingestion stages.

Every stage reports input / accepted / rejected / duplicated / transformed / loaded counts.
Records are persisted to PostgreSQL when it is reachable and ALWAYS to results/quality/*.json,
so a PostgreSQL outage never hides what happened to MongoDB/InfluxDB/Neo4j loads."""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from psycopg.types.json import Jsonb

from config.settings import get_settings
from backend.core.logging_setup import get_logger

log = get_logger(__name__)
_OPEN: dict[str, "RunTracker"] = {}
_OPEN_LOCK = threading.Lock()


def fail_open_trackers(message: str) -> int:
    """Close any tracker of the current thread left open by an exception (no orphan 'running' rows)."""
    me = threading.get_ident()
    with _OPEN_LOCK:
        mine = [t for t in _OPEN.values() if t._thread == me]
    for t in mine:
        t.add("failed")
        t.finish("failed", message[:1000])
    return len(mine)


@dataclass
class RunTracker:
    stage: str
    source: str
    params: dict = field(default_factory=dict)
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    counts: dict[str, int] = field(default_factory=lambda: {k: 0 for k in (
        "input", "accepted", "rejected", "duplicated", "transformed", "loaded", "failed")})
    issues: list[dict] = field(default_factory=list)
    dead_letters: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.perf_counter)
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    _pg_ok: bool = True
    _thread: int = field(default_factory=threading.get_ident)

    def __post_init__(self) -> None:
        with _OPEN_LOCK:
            _OPEN[self.run_id] = self
        self._pg("INSERT INTO integ.integration_runs (run_id, stage, status, run_mode, params) "
                 "VALUES (%s,%s,'running',%s,%s) ON CONFLICT (run_id) DO NOTHING",
                 (self.run_id, self.stage, get_settings().run_mode, Jsonb(self.params)))

    def add(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def issue(self, kind: str, message: str, count: int = 1) -> None:
        for it in self.issues:
            if it["kind"] == kind and it["message"] == message:
                it["count"] += count
                return
        self.issues.append({"kind": kind, "message": message, "count": count})

    def reject(self, record_ref: str, error_type: str, message: str, payload: Any = None) -> None:
        self.add("rejected")
        self.issue(error_type, message)
        if len(self.dead_letters) < 5000:
            self.dead_letters.append({"record_ref": record_ref, "error_type": error_type,
                                      "message": message, "payload": payload})

    def finish(self, status: str | None = None, message: str | None = None) -> dict:
        with _OPEN_LOCK:
            _OPEN.pop(self.run_id, None)
        duration = time.perf_counter() - self.started
        if status is None:
            status = "succeeded" if self.counts.get("failed", 0) == 0 else "partial"
        summary = {"run_id": self.run_id, "stage": self.stage, "source": self.source, "status": status,
                   "run_mode": get_settings().run_mode, "started_at": self.started_at,
                   "duration_s": round(duration, 3), "counts": self.counts, "issues": self.issues,
                   "dead_letter_count": len(self.dead_letters), "message": message, "params": self.params}
        self._pg("UPDATE integ.integration_runs SET status=%s, counts=%s, finished_at=now(), duration_s=%s, "
                 "message=%s WHERE run_id=%s", (status, Jsonb(self.counts), duration, message, self.run_id))
        self._pg("INSERT INTO quality.reports (source, run_id, counts, issues) VALUES (%s,%s,%s,%s)",
                 (self.source, self.run_id, Jsonb(self.counts), Jsonb(self.issues)))
        if self.dead_letters:
            self._pg_many("INSERT INTO integ.integration_errors (run_id, stage, source, record_ref, error_type, "
                          "message, payload) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                          [(self.run_id, self.stage, self.source, d["record_ref"], d["error_type"], d["message"],
                            Jsonb(_jsonable(d["payload"]))) for d in self.dead_letters[:2000]])
        out = get_settings().resolved_results_root() / "quality"
        out.mkdir(parents=True, exist_ok=True)
        with open(out / f"{self.stage}_{self.source}_latest.json", "w", encoding="utf-8") as fh:
            json.dump(summary | {"dead_letters_sample": self.dead_letters[:200]}, fh, indent=2, default=str)
        log.info("%s/%s finished %s in %.1fs counts=%s", self.stage, self.source, status, duration, self.counts)
        return summary

    # PostgreSQL bookkeeping is best-effort; failure is recorded but never aborts the stage.
    def _pg(self, sql: str, params: tuple) -> None:
        if not self._pg_ok:
            return
        try:
            from backend.database.postgres.connection import execute
            execute(sql, params)
        except Exception as exc:
            self._pg_ok = False
            log.warning("run tracking in PostgreSQL unavailable (%s); JSON report only", exc)

    def _pg_many(self, sql: str, rows: list[tuple]) -> None:
        if not self._pg_ok:
            return
        try:
            from backend.database.postgres.connection import conn
            with conn() as c, c.cursor() as cur:
                cur.executemany(sql, rows)
                c.commit()
        except Exception as exc:
            log.warning("dead-letter persistence failed: %s", exc)


def _jsonable(obj: Any) -> Any:
    try:
        return json.loads(json.dumps(obj, default=str))
    except Exception:
        return {"repr": repr(obj)[:2000]}
