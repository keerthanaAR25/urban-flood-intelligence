"""End-to-end pipeline orchestration. Each stage is independent: a failing database does not stop
stages that do not depend on it; failures are reported in the stage result."""
from __future__ import annotations

from typing import Any, Callable

from backend.core.logging_setup import get_logger

log = get_logger(__name__)


def initialize_databases() -> dict:
    out: dict[str, Any] = {}
    for name, fn in [("postgres", lambda: __import__("backend.database.postgres.connection", fromlist=["x"]).apply_migrations()),
                     ("mongodb", lambda: __import__("backend.database.mongodb.connection", fromlist=["x"]).initialize()),
                     ("influxdb", lambda: __import__("backend.database.influxdb.connection", fromlist=["x"]).initialize()),
                     ("neo4j", lambda: __import__("backend.database.neo4j.connection", fromlist=["x"]).initialize())]:
        try:
            out[name] = {"status": "initialized", "detail": fn()}
        except Exception as exc:
            out[name] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}",
                         "remediation": getattr(exc, "remediation", None)}
    return out


def _safe(name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as exc:
        log.exception("stage %s failed", name)
        from backend.ingestion.tracking import fail_open_trackers
        fail_open_trackers(f"{type(exc).__name__}: {exc}")
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}", "remediation": getattr(exc, "remediation", None)}


def ingest_postgres() -> dict:
    from backend.ingestion.postgres_ingest import ingest_all_postgres
    return _safe("ingest_postgres", ingest_all_postgres)


def ingest_mongodb() -> dict:
    from backend.ingestion.mongo_ingest import ingest_storm_events
    return _safe("ingest_mongodb", ingest_storm_events)


def ingest_influxdb() -> dict:
    from backend.ingestion.influx_ingest import ingest_observations
    return _safe("ingest_influxdb", ingest_observations)


def satellite() -> dict:
    from backend.satellite.sen1floods11 import run_pipeline
    return _safe("satellite", run_pipeline)


def integration() -> dict:
    from backend.integration.engine import run_integration
    return _safe("integration", run_integration)


def spatial_analysis() -> dict:
    from backend.geospatial.spatial_analysis import run_spatial_analysis
    return _safe("spatial_analysis", run_spatial_analysis)


def graph_sync() -> dict:
    from backend.graph.builder import sync_graph
    return _safe("graph_sync", sync_graph)


def ranking() -> dict:
    from backend.prioritization.engine import run_ranking
    r = _safe("ranking", run_ranking)
    if isinstance(r, dict) and "results" in r:
        r = {k: v for k, v in r.items() if k not in ("results", "sensitivity")} | {"top10": r["results"][:10]}
    return r


def full_pipeline() -> dict:
    from backend.discovery.inventory import discover
    out: dict[str, Any] = {}
    out["discover"] = _safe("discover", lambda: {k: v for k, v in discover().items() if k != "files"})
    out["initialize"] = initialize_databases()
    out["ingest_postgres"] = ingest_postgres()
    out["ingest_mongodb"] = ingest_mongodb()
    out["ingest_influxdb"] = ingest_influxdb()
    out["satellite"] = satellite()
    out["integration"] = integration()      # includes spatial derivation, graph sync, reconciliation
    out["ranking"] = ranking()
    return out


STAGE_FUNCTIONS: dict[str, Callable[[], Any]] = {
    "initialize": initialize_databases, "ingest_postgres": ingest_postgres, "ingest_mongodb": ingest_mongodb,
    "ingest_influxdb": ingest_influxdb, "satellite": satellite, "integration": integration,
    "spatial_analysis": spatial_analysis, "graph_sync": graph_sync, "ranking": ranking, "full_pipeline": full_pipeline,
}
