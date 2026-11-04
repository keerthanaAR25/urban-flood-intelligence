"""/impact-analysis, /priority-ranking, /benchmarks, /exports."""
from __future__ import annotations

import io
import json

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from config.settings import get_settings, scoring_cfg
from backend.api.common import jsonable, safe_child
from backend.core import jobs

router = APIRouter()


@router.get("/impact-analysis/flood-areas", tags=["impact-analysis"])
def impact_flood_areas(limit: int = Query(200, le=2000)):
    from backend.database.postgres.connection import query
    return jsonable(query("""
        SELECT f.canonical_id, f.extent_type, f.source_ref, f.confidence, f.event_canonical_id, f.valid_from,
               round(f.area_m2::numeric) area_m2,
               (SELECT count(*) FROM analytics.road_exposure e WHERE e.flood_canonical_id=f.canonical_id) roads,
               (SELECT round(sum(intersect_length_m)::numeric) FROM analytics.road_exposure e WHERE e.flood_canonical_id=f.canonical_id) road_length_m,
               (SELECT count(*) FROM analytics.facility_exposure e WHERE e.flood_canonical_id=f.canonical_id) facilities,
               (SELECT round(sum(estimated_exposed_population)::numeric) FROM analytics.population_exposure e
                 WHERE e.flood_canonical_id=f.canonical_id) est_population
        FROM core.flood_extents f WHERE f.in_study_area ORDER BY facilities DESC, roads DESC LIMIT %s""", (limit,)))


@router.get("/impact-analysis/flood-areas/{flood_id:path}", tags=["impact-analysis"])
def impact_detail(flood_id: str):
    from backend.database.postgres.connection import query
    fa = query("""SELECT canonical_id, extent_type, source_ref, confidence, derivation, event_canonical_id,
                         valid_from, valid_to, area_m2, ST_AsGeoJSON(geom,6)::json geometry
                  FROM core.flood_extents WHERE canonical_id=%s""", (flood_id,))
    if not fa:
        raise HTTPException(404, "flood area not found")
    roads = query("""SELECT e.road_canonical_id, r.fullname, r.mtfcc, e.intersect_length_m, e.intersect_pct
                     FROM analytics.road_exposure e JOIN core.roads r ON r.canonical_id=e.road_canonical_id
                     WHERE e.flood_canonical_id=%s ORDER BY e.intersect_length_m DESC LIMIT 500""", (flood_id,))
    facs = query("""SELECT e.facility_canonical_id, f.name, f.facility_type, e.distance_m, e.within_extent,
                           a.access_roads_total, a.access_roads_exposed, a.isolated_from_main_network, a.status access_status
                    FROM analytics.facility_exposure e JOIN core.facilities f ON f.canonical_id=e.facility_canonical_id
                    LEFT JOIN analytics.accessibility a ON a.facility_canonical_id=e.facility_canonical_id
                    WHERE e.flood_canonical_id=%s ORDER BY e.distance_m""", (flood_id,))
    pop = query("SELECT * FROM analytics.population_exposure WHERE flood_canonical_id=%s", (flood_id,))
    obs = query("""SELECT * FROM analytics.event_station_links WHERE event_canonical_id=%s""",
                (fa[0]["event_canonical_id"],)) if fa[0]["event_canonical_id"] else []
    warnings = []
    if fa[0]["extent_type"] == "reported_location_buffer":
        warnings.append("Evidence is a buffer around a NOAA reported location, not a mapped inundation extent.")
    if not pop:
        warnings.append("No population-area overlap computed (tract/block-group geometries unavailable or no overlap).")
    if not obs:
        warnings.append("No gauge observations aligned with this evidence: environmental severity unknown.")
    if facs and all(f["access_status"] in (None, "not_computed") for f in facs):
        warnings.append("Accessibility not computed for affected facilities.")
    return jsonable({"flood_area": fa[0], "roads": roads, "facilities": facs, "population": pop,
                     "observations": obs, "warnings": warnings,
                     "methods": {"road_exposure": "geometric intersection length (not passability)",
                                 "facility_exposure": f"ST_DWithin {scoring_cfg()['exposure_buffer_m']} m",
                                 "accessibility": "estimated (TIGER topology; exposed segments removed as worst case)",
                                 "population": "area-weighted overlay, uniform density assumption"}})


class RankingRequest(BaseModel):
    weights: dict[str, float] | None = Field(None, description="factor -> non-negative weight; defaults to config")
    persist: bool = True
    with_sensitivity: bool = True


@router.post("/priority-ranking/run", tags=["priority-ranking"])
def ranking_run(req: RankingRequest):
    from backend.prioritization.engine import run_ranking
    from backend.prioritization.scoring import validate_weights
    if req.weights:
        try:
            validate_weights(req.weights)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
    return jsonable(run_ranking(req.weights, req.persist, req.with_sensitivity))


@router.get("/priority-ranking/latest", tags=["priority-ranking"])
def ranking_latest():
    from backend.prioritization.engine import latest_run
    r = latest_run()
    if r is None:
        raise HTTPException(404, detail={"message": "no ranking yet", "remediation": "POST /priority-ranking/run"})
    return jsonable(r)


@router.get("/priority-ranking/history", tags=["priority-ranking"])
def ranking_history(limit: int = Query(50, le=500)):
    from backend.prioritization.engine import run_history
    return jsonable(run_history(limit))


@router.get("/priority-ranking/config", tags=["priority-ranking"])
def ranking_config():
    return scoring_cfg()


@router.get("/satellite/evaluation", tags=["satellite"])
def satellite_evaluation():
    """Sen1Floods11 flood-extraction evaluation (Otsu baseline vs tuned threshold) written by the satellite pipeline."""
    p = get_settings().resolved_results_root() / "models" / "sen1floods11" / "evaluation.json"
    if not p.exists():
        raise HTTPException(404, detail={"message": "no satellite evaluation yet",
                                         "remediation": "run: python scripts/run_satellite.py"})
    with open(p, "r", encoding="utf-8") as fh:
        return jsonable(json.load(fh))


class BenchmarkRequest(BaseModel):
    workloads: list[str] | None = None
    scales: list[float] | None = Field(None, description="fractions in (0,1]")
    warmup: int = Field(2, ge=0, le=20)
    repetitions: int = Field(10, ge=1, le=200)
    confirm: bool = False


@router.get("/benchmarks/workloads", tags=["benchmarks"])
def bench_workloads():
    from backend.benchmarking.workloads import REGISTRY
    return [{"id": w.id, "database": w.database, "category": w.category, "description": w.description,
             "comparable_group": w.comparable_group, "semantics_note": w.semantics_note, "mutating": w.mutating}
            for w in REGISTRY.values()]


@router.post("/benchmarks/run", tags=["benchmarks"])
def bench_run(req: BenchmarkRequest):
    from backend.benchmarking.runner import run_experiment
    if req.scales and any(not 0 < s <= 1 for s in req.scales):
        raise HTTPException(422, "scales must be in (0,1]")
    from backend.benchmarking.workloads import REGISTRY
    if any(REGISTRY[w].mutating for w in (req.workloads or []) if w in REGISTRY) and not req.confirm:
        raise HTTPException(400, detail={"message": "mutating workloads selected", "remediation": "confirm=true"})
    return {"job_id": jobs.submit("benchmark", run_experiment, {"workload_ids": req.workloads, "scales": req.scales,
                                                                "warmup": req.warmup, "repetitions": req.repetitions})}


@router.post("/benchmarks/prepare", tags=["benchmarks"])
def bench_prepare():
    from backend.benchmarking.runner import prepare_mirrors
    return {"job_id": jobs.submit("benchmark_prepare", prepare_mirrors)}


@router.get("/benchmarks/experiments", tags=["benchmarks"])
def bench_list():
    from backend.benchmarking.runner import list_experiments
    return list_experiments()


@router.get("/benchmarks/experiments/{exp_id}", tags=["benchmarks"])
def bench_get(exp_id: str):
    from backend.benchmarking.runner import load_experiment
    try:
        return jsonable(load_experiment(exp_id))
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "experiment not found")


EXPORT_DIRS = {"rankings", "benchmarks", "inventory", "quality", "models", "reports", "exports"}


@router.get("/exports", tags=["exports"])
def exports_list():
    root = get_settings().resolved_results_root()
    return {d: sorted(p.name for p in (root / d).glob("*") if p.is_file()) for d in EXPORT_DIRS if (root / d).exists()}


# Declared BEFORE /exports/{folder}/{name}: otherwise "query" is captured as a folder name.
@router.get("/exports/query/{dataset}", tags=["exports"])
def exports_query(dataset: str, fmt: str = Query("csv", pattern="^(csv|geojson|json)$")):
    """Export analytical tables (bounded) as CSV / GeoJSON / JSON."""
    from backend.database.postgres.connection import query
    sql = {
        "facilities": "SELECT canonical_id, facility_type, name, capacity, ST_AsGeoJSON(geom)::json geometry FROM core.facilities WHERE duplicate_of IS NULL",
        "flood_extents": "SELECT canonical_id, extent_type, source_ref, confidence, in_study_area, ST_AsGeoJSON(geom,6)::json geometry FROM core.flood_extents",
        "road_exposure": "SELECT e.*, ST_AsGeoJSON(r.geom,6)::json geometry FROM analytics.road_exposure e JOIN core.roads r ON r.canonical_id=e.road_canonical_id",
        "facility_exposure": "SELECT * FROM analytics.facility_exposure",
        "accessibility": "SELECT * FROM analytics.accessibility",
        "population_exposure": "SELECT * FROM analytics.population_exposure",
    }.get(dataset)
    if sql is None:
        raise HTTPException(404, "unknown dataset")
    rows = query(sql + " LIMIT 200000")
    if fmt == "geojson":
        from backend.api.common import features
        body = json.dumps(jsonable(features(rows)))
        return StreamingResponse(io.StringIO(body), media_type="application/geo+json",
                                 headers={"Content-Disposition": f"attachment; filename={dataset}.geojson"})
    if fmt == "json":
        return jsonable(rows)
    df = pd.DataFrame([{k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()} for r in rows])
    return StreamingResponse(io.StringIO(df.to_csv(index=False)), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={dataset}.csv"})


@router.get("/exports/{folder}/{name}", tags=["exports"])
def exports_get(folder: str, name: str):
    if folder not in EXPORT_DIRS:
        raise HTTPException(404, "unknown export folder")
    p = safe_child(get_settings().resolved_results_root() / folder, name)
    if not p.exists():
        raise HTTPException(404, "file not found")
    return FileResponse(p, filename=p.name)