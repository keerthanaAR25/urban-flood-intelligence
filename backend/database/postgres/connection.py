"""PostgreSQL connection pool with statement timeouts."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from config.settings import PROJECT_ROOT, database_cfg, get_settings
from backend.core.errors import DatabaseUnavailable
from backend.core.logging_setup import get_logger

log = get_logger(__name__)
_POOL: ConnectionPool | None = None
_LOCK = threading.Lock()
MIGRATIONS = PROJECT_ROOT / "migrations" / "postgres"


def pool() -> ConnectionPool:
    global _POOL
    with _LOCK:
        if _POOL is None:
            cfg = database_cfg()["postgres"]
            timeout = cfg.get("statement_timeout_ms", 120000)
            _POOL = ConnectionPool(
                get_settings().pg_conninfo() + f" options='-c statement_timeout={timeout}'",
                min_size=cfg.get("pool_min", 1), max_size=cfg.get("pool_max", 8),
                kwargs={"row_factory": dict_row, "autocommit": False}, open=False, timeout=10)
            try:
                _POOL.open(wait=True, timeout=10)
            except Exception as exc:
                _POOL = None
                raise DatabaseUnavailable(
                    f"PostgreSQL unreachable: {exc}",
                    remediation="Start PostgreSQL/PostGIS (docker compose up -d postgres) and check PG_* in .env") from exc
    return _POOL


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    try:
        p = pool()
    except DatabaseUnavailable:
        raise
    with p.connection() as c:
        yield c


def query(sql: str, params: Any = None) -> list[dict]:
    with conn() as c, c.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def execute(sql: str, params: Any = None) -> int:
    with conn() as c, c.cursor() as cur:
        cur.execute(sql, params)
        c.commit()
        return cur.rowcount


def health() -> dict:
    try:
        rows = query("SELECT version() AS v, postgis_lib_version() AS pg, "
                     "(SELECT max(version) FROM meta.schema_version) AS schema_version")
        r = rows[0]
        return {"status": "up", "version": r["v"].split(",")[0], "postgis": r["pg"],
                "schema_version": r["schema_version"]}
    except DatabaseUnavailable as exc:
        return {"status": "down", "error": exc.message, "remediation": exc.remediation}
    except psycopg.errors.UndefinedTable:
        return {"status": "up", "schema_version": None, "remediation": "run scripts/initialize_databases.py"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def apply_migrations() -> list[str]:
    applied = []
    with conn() as c:
        for path in sorted(Path(MIGRATIONS).glob("*.sql")):
            with c.cursor() as cur:
                cur.execute(path.read_text(encoding="utf-8"))
            c.commit()
            applied.append(path.name)
    log.info("postgres migrations applied: %s", applied)
    return applied


def close() -> None:
    global _POOL
    with _LOCK:
        if _POOL is not None:
            _POOL.close()
            _POOL = None
