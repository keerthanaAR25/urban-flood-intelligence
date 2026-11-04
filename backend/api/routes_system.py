"""/health, /datasets, /data-quality, /pipeline, /integration, /system routes."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from config.settings import get_settings
from backend.api.common import jsonable
from backend.core import jobs
from backend.core.logging_setup import tail_log

router = APIRouter()


@router.get("/health", tags=["health"])
def health():
    from backend.monitoring.health import all_health
    h = all_health()
    up = sum(1 for v in h.values() if v.get("status") == "up")
    return jsonable({"overall": "healthy" if up == 4 else "degraded" if up else "down", "databases_up": up,
                     "databases": h, "run_mode": get_settings().run_mode})


@router.get("/datasets", tags=["datasets"])
def datasets(source: str | None = None, q: str | None = None):
    from backend.discovery.inventory import load_inventory
    inv = load_inventory()
    if inv is None:
        raise HTTPException(404, detail={"message": "no inventory yet", "remediation": "POST /datasets/discover"})
    files = inv.get("files", [])
    if source:
        files = [f for f in files if f["source"] == source]
    if q:
        files = [f for f in files if q.lower() in f["path"].lower()]
    return jsonable({k: v for k, v in inv.items() if k != "files"} | {"files": files})


@router.post("/datasets/discover", tags=["datasets"])
def discover_datasets(background: bool = True):
    from backend.discovery.inventory import discover
    if background:
        return {"job_id": jobs.submit("discover", discover)}
    r = discover()
    return jsonable({k: v for k, v in r.items() if k != "files"})


@router.get("/data-quality", tags=["data-quality"])
def data_quality():
    import json
    d = get_settings().resolved_results_root() / "quality"
    reports = []
    for p in sorted(d.glob("*_latest.json")):
        with open(p, "r", encoding="utf-8") as fh:
            r = json.load(fh)
        r.pop("dead_letters_sample", None)
        reports.append(r)
    out = {"stage_reports": reports}
    try:
        from backend.database.mongodb.repository import quality_report
        out["mongodb_events"] = quality_report()
    except Exception as exc:
        out["mongodb_events"] = {"unavailable": str(exc)}
    return jsonable(out)


@router.get("/data-quality/dead-letters", tags=["data-quality"])
def dead_letters(stage: str, source: str, limit: int = Query(200, le=200)):
    import json
    from backend.api.common import safe_child
    d = get_settings().resolved_results_root() / "quality"
    p = safe_child(d, f"{stage}_{source}_latest.json")
    if not p.exists():
        raise HTTPException(404, "no report for this stage/source")
    with open(p, "r", encoding="utf-8") as fh:
        return jsonable(json.load(fh).get("dead_letters_sample", [])[:limit])


STAGES = Literal["initialize", "ingest_postgres", "ingest_mongodb", "ingest_influxdb", "satellite", "integration",
                 "spatial_analysis", "graph_sync", "ranking", "full_pipeline"]


class PipelineRequest(BaseModel):
    stage: STAGES
    confirm: bool = Field(False, description="must be true for stages that modify databases")


@router.post("/pipeline/run", tags=["pipeline"])
def run_stage(req: PipelineRequest):
    if not req.confirm:
        raise HTTPException(400, detail={"message": "confirmation required", "remediation": "set confirm=true"})
    from backend.services.pipeline import STAGE_FUNCTIONS
    return {"job_id": jobs.submit(req.stage, STAGE_FUNCTIONS[req.stage]), "stage": req.stage}


@router.get("/pipeline/jobs", tags=["pipeline"])
def list_jobs(limit: int = Query(50, le=500), kind: str | None = None):
    return jsonable(jobs.recent(limit, kind))


@router.get("/pipeline/jobs/{job_id}", tags=["pipeline"])
def job(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return jsonable(j)


@router.get("/integration/runs", tags=["integration"])
def integration_runs(limit: int = Query(100, le=1000)):
    from backend.database.postgres.connection import query
    return jsonable(query("SELECT * FROM integ.integration_runs ORDER BY started_at DESC LIMIT %s", (limit,)))


@router.get("/integration/errors", tags=["integration"])
def integration_errors(run_id: str | None = None, limit: int = Query(200, le=2000)):
    from backend.database.postgres.connection import query
    if run_id:
        return jsonable(query("SELECT * FROM integ.integration_errors WHERE run_id=%s ORDER BY error_id DESC LIMIT %s",
                              (run_id, limit)))
    return jsonable(query("SELECT * FROM integ.integration_errors ORDER BY error_id DESC LIMIT %s", (limit,)))


@router.get("/integration/sync-status", tags=["integration"])
def sync_status():
    from backend.database.postgres.connection import query
    return jsonable(query("SELECT *, now() - last_synced_at AS lag FROM integ.sync_status ORDER BY 1,2,3"))


@router.get("/integration/reconciliation", tags=["integration"])
def reconciliation(limit: int = Query(100, le=1000)):
    from backend.database.postgres.connection import query
    return jsonable(query("SELECT * FROM integ.reconciliation ORDER BY recon_id DESC LIMIT %s", (limit,)))


@router.get("/integration/canonical", tags=["integration"])
def canonical(entity_type: str | None = None, q: str | None = None, limit: int = Query(100, le=1000), offset: int = 0):
    from backend.database.postgres.connection import query
    where, p = ["TRUE"], []
    if entity_type:
        where.append("entity_type=%s"); p.append(entity_type)
    if q:
        where.append("(canonical_id ILIKE %s OR source_id ILIKE %s)"); p += [f"%{q}%", f"%{q}%"]
    rows = query(f"""SELECT canonical_id, entity_type, source_system, source_id, home_database, first_seen, last_seen
                     FROM integ.canonical_entities WHERE {' AND '.join(where)} ORDER BY canonical_id LIMIT %s OFFSET %s""",
                 p + [limit, offset])
    summary = query("SELECT entity_type, home_database, count(*) n FROM integ.canonical_entities GROUP BY 1,2 ORDER BY 1")
    return jsonable({"items": rows, "summary": summary})


@router.post("/integration/run", tags=["integration"])
def run_integration(confirm: bool = False, steps: list[str] | None = None):
    if not confirm:
        raise HTTPException(400, detail={"message": "confirmation required", "remediation": "confirm=true"})
    from backend.integration.engine import run_integration as ri
    return {"job_id": jobs.submit("integration", ri, {"steps": steps})}


@router.get("/system/config", tags=["system"])
def system_config():
    return get_settings().public_summary()


@router.get("/system/logs", tags=["system"])
def logs(lines: int = Query(200, le=2000), level: str | None = None):
    return tail_log(lines, level)


@router.get("/system/info", tags=["system"])
def system_info():
    import platform
    import sys
    from backend.monitoring.health import all_health
    h = all_health()
    return jsonable({"service": "urban-flood-intelligence", "version": "0.1.0", "python": sys.version.split()[0],
                     "platform": platform.platform(), "schema_version": h["postgres"].get("schema_version"),
                     "database_versions": {k: v.get("version") for k, v in h.items()},
                     "last_successful": {k: (jobs.last_success(k) or {}).get("finished_at")
                                         for k in ("discover", "full_pipeline", "integration", "ranking")}})
