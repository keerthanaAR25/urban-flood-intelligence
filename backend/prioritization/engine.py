"""Gathers evidence from the four stores and produces a persisted, auditable ranking run."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd
from psycopg.types.json import Jsonb

from config.settings import get_settings, scoring_cfg
from backend.core.logging_setup import get_logger
from backend.database.postgres.connection import conn, query
from backend.prioritization.scoring import Candidate, factor_correlations, rank, sensitivity
from backend.utils.stats import minmax

log = get_logger(__name__)


def gather_candidates() -> tuple[list[Candidate], list[str]]:
    cfg = scoring_cfg()
    warnings: list[str] = []
    buf = float(cfg["exposure_buffer_m"])
    rows = query("""
        SELECT f.canonical_id, f.name, f.facility_type,
               max(fe.confidence * CASE WHEN fe.within_extent THEN 1.0 ELSE GREATEST(0, 1 - fe.distance_m / %s) END) exposure,
               min(fe.distance_m) nearest_m,
               array_agg(DISTINCT fx.extent_type) evidence_types,
               array_agg(DISTINCT fx.event_canonical_id) FILTER (WHERE fx.event_canonical_id IS NOT NULL) events,
               array_agg(DISTINCT fx.canonical_id) flood_areas
        FROM core.facilities f
        JOIN analytics.facility_exposure fe ON fe.facility_canonical_id = f.canonical_id
        JOIN core.flood_extents fx ON fx.canonical_id = fe.flood_canonical_id
        WHERE f.duplicate_of IS NULL
        GROUP BY f.canonical_id, f.name, f.facility_type""", (buf,))
    if not rows:
        return [], ["no facility lies within the exposure buffer of any in-study-area flood evidence"]
    ids = [r["canonical_id"] for r in rows]
    acc = {r["facility_canonical_id"]: r for r in query(
        "SELECT * FROM analytics.accessibility WHERE facility_canonical_id = ANY(%s)", (ids,))}
    pop = {r["facility_canonical_id"]: r["total_population"] for r in query(
        """SELECT fpa.facility_canonical_id, max(p.total_population) total_population
           FROM analytics.facility_population_area fpa JOIN core.population_estimates p ON p.geoid=fpa.geoid
           WHERE fpa.facility_canonical_id = ANY(%s) GROUP BY 1""", (ids,))}
    sev = {r["event_canonical_id"]: r["pct"] for r in query(
        """SELECT event_canonical_id, max(peak_percentile) pct FROM analytics.event_station_links
           WHERE peak_parameter='00065' OR peak_parameter='00060' GROUP BY 1""")}
    graph: dict[str, dict] = {}
    try:
        from backend.graph.queries import graph_dependency_metrics
        graph = graph_dependency_metrics()
    except Exception as exc:
        warnings.append(f"Neo4j unavailable ({type(exc).__name__}): graph_dependency factor missing for all facilities")
    crit = cfg["criticality_by_type"]
    pop_norm = dict(zip(ids, minmax([pop.get(i) for i in ids])))
    g_raw = [graph[i]["distinct_flood_areas"] if i in graph else None for i in ids]
    g_norm = dict(zip(ids, minmax(g_raw)))
    cands = []
    for r in rows:
        fid = r["canonical_id"]
        a = acc.get(fid)
        access = None
        if a and a["access_roads_total"] > 0:
            access = 1.0 if a["isolated_from_main_network"] else float(a["exposed_fraction"])
        sevs = [sev[e] for e in (r["events"] or []) if sev.get(e) is not None]
        cands.append(Candidate(
            facility_id=fid, name=r["name"], facility_type=r["facility_type"],
            factors={"flood_exposure": float(r["exposure"]) if r["exposure"] is not None else None,
                     "environmental_severity": max(sevs) if sevs else None,
                     "access_impact": access,
                     "criticality": float(crit.get(r["facility_type"], crit["default"])),
                     "population_context": pop_norm.get(fid),
                     "graph_dependency": g_norm.get(fid)},
            evidence={"nearest_flood_evidence_m": r["nearest_m"], "evidence_types": r["evidence_types"],
                      "flood_areas": r["flood_areas"][:20], "events": (r["events"] or [])[:20],
                      "access_roads_total": a["access_roads_total"] if a else None,
                      "access_roads_exposed": a["access_roads_exposed"] if a else None,
                      "isolated": a["isolated_from_main_network"] if a else None,
                      "accessibility_status": a["status"] if a else "not_computed",
                      "population_area_total": pop.get(fid), "peak_percentile": max(sevs) if sevs else None,
                      "graph": graph.get(fid)}))
    if all(c.factors["population_context"] is None for c in cands):
        warnings.append("population_context missing for all facilities (no tract/block-group geometries loaded)")
    if all(c.factors["environmental_severity"] is None for c in cands):
        warnings.append("environmental_severity missing for all facilities (no event-station observation links)")
    return cands, warnings


def run_ranking(weights: dict[str, float] | None = None, persist: bool = True,
                with_sensitivity: bool = True) -> dict[str, Any]:
    cfg = scoring_cfg()
    w = weights or cfg["weights"]
    cands, warnings = gather_candidates()
    results = rank(cands, w, cfg["required_factors"], cfg["min_evidence_completeness"])
    corr, cwarn = factor_correlations(cands, cfg["correlation_warning_threshold"])
    warnings += cwarn
    sens = sensitivity(cands, w, cfg["required_factors"], cfg["min_evidence_completeness"],
                       cfg["sensitivity"]["perturbation"], cfg["sensitivity"]["monte_carlo_draws"],
                       cfg["sensitivity"]["top_k"]) if with_sensitivity and cands else None
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    n_ranked = sum(1 for r in results if r["status"] == "ranked")
    out = {"ranking_run_id": run_id, "config_version": cfg["version"], "weights": w, "run_mode": get_settings().run_mode,
           "params": {k: cfg[k] for k in ("required_factors", "min_evidence_completeness", "exposure_buffer_m",
                                           "access_road_radius_m")},
           "n_candidates": len(cands), "n_ranked": n_ranked, "n_withheld": len(results) - n_ranked,
           "warnings": warnings, "factor_correlations": corr, "sensitivity": sens, "results": results,
           "generated_at": datetime.now(timezone.utc).isoformat(),
           "disclaimer": "Research decision-support indicator. Not an official emergency instruction; "
                         "no autonomous dispatch."}
    if persist:
        _persist(out)
    return out


def _persist(out: dict) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO analytics.ranking_runs (ranking_run_id, config_version, weights, params, run_mode,
                       n_candidates, n_ranked, n_withheld, warnings) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (out["ranking_run_id"], out["config_version"], Jsonb(out["weights"]), Jsonb(out["params"]),
                     out["run_mode"], out["n_candidates"], out["n_ranked"], out["n_withheld"], Jsonb(out["warnings"])))
        cur.executemany("""INSERT INTO analytics.impact_scores (ranking_run_id, facility_canonical_id, rank, score, status,
                           evidence_completeness, factors, explanation) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        [(out["ranking_run_id"], r["facility_id"], r["rank"], r["score"], r["status"],
                          r["evidence_completeness"], Jsonb({"factors": r["factors"], "evidence": r["evidence"]}),
                          r["explanation"]) for r in out["results"]])
        c.commit()
    d = get_settings().resolved_results_root() / "rankings"
    d.mkdir(parents=True, exist_ok=True)
    flat = [{"rank": r["rank"], "facility_id": r["facility_id"], "name": r["name"], "type": r["facility_type"],
             "score": r["score"], "status": r["status"], "evidence_completeness": r["evidence_completeness"],
             **{f"{k}_value": v["value"] for k, v in r["factors"].items()},
             **{f"{k}_contribution": v["contribution"] for k, v in r["factors"].items()},
             "explanation": r["explanation"]} for r in out["results"]]
    pd.DataFrame(flat).to_csv(d / f"ranking_{out['ranking_run_id']}.csv", index=False)
    with open(d / f"ranking_{out['ranking_run_id']}.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)


def latest_run() -> dict | None:
    runs = query("SELECT * FROM analytics.ranking_runs ORDER BY created_at DESC LIMIT 1")
    if not runs:
        return None
    r = runs[0]
    r["results"] = query("""SELECT s.*, f.name, f.facility_type FROM analytics.impact_scores s
                            LEFT JOIN core.facilities f ON f.canonical_id = s.facility_canonical_id
                            WHERE ranking_run_id=%s ORDER BY rank NULLS LAST""", (r["ranking_run_id"],))
    return r


def run_history(limit: int = 50) -> list[dict]:
    return query("SELECT * FROM analytics.ranking_runs ORDER BY created_at DESC LIMIT %s", (limit,))
