"""Database-specific and domain routes: /postgres /mongo /influx /neo4j /roads /facilities /population
/flood-extents /flood-events /water-observations /spatial-analysis."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query

from backend.api.common import features, jsonable, parse_bbox

router = APIRouter()


# ------------------------------------------------------------ PostgreSQL / PostGIS
@router.get("/postgres/summary", tags=["postgres"])
def pg_summary():
    from backend.database.postgres import repository as r
    return jsonable({"counts": r.counts(), "tables": r.table_sizes()})


@router.get("/postgres/indexes", tags=["postgres"])
def pg_indexes():
    from backend.database.postgres.repository import index_status
    return jsonable(index_status())


@router.get("/postgres/explain/{workload}", tags=["postgres"])
def pg_explain(workload: str):
    from backend.database.postgres.repository import EXPLAIN_WORKLOADS, explain
    if workload not in EXPLAIN_WORKLOADS:
        raise HTTPException(404, detail={"message": "unknown workload", "available": list(EXPLAIN_WORKLOADS)})
    return jsonable(explain(workload))


@router.get("/roads", tags=["roads"])
def roads(q: str | None = None, mtfcc: str | None = None, bbox: str | None = None, exposed_only: bool = False,
          limit: int = Query(200, ge=1, le=5000), offset: int = Query(0, ge=0), geojson: bool = False):
    from backend.database.postgres.repository import roads as rr
    res = rr(q, mtfcc, parse_bbox(bbox), exposed_only, limit, offset)
    return jsonable(features(res["rows"]) | {"elapsed_ms": res["elapsed_ms"]} if geojson else res)


@router.get("/facilities", tags=["facilities"])
def facilities(facility_type: str | None = None, q: str | None = None, bbox: str | None = None,
               limit: int = Query(500, ge=1, le=5000), offset: int = Query(0, ge=0)):
    from backend.database.postgres.repository import facilities as rf
    return jsonable(rf(facility_type, q, parse_bbox(bbox), limit, offset))


@router.get("/facilities/near", tags=["facilities"])
def facilities_near(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-90, le=90),
                    radius_m: float = Query(2000, gt=0, le=50000), limit: int = Query(100, le=1000)):
    from backend.database.postgres.repository import facilities_near as fn
    return jsonable(fn(lon, lat, radius_m, limit))


@router.get("/population", tags=["population"])
def population(limit: int = Query(500, le=5000), offset: int = 0):
    from backend.database.postgres.repository import population as rp
    return jsonable(rp(limit, offset))


@router.get("/flood-extents", tags=["flood-extents"])
def flood_extents(in_study_area: bool | None = None, extent_type: str | None = None,
                  limit: int = Query(500, le=5000), offset: int = 0):
    from backend.database.postgres.repository import flood_extents as rf
    return jsonable(rf(in_study_area, extent_type, limit, offset))


@router.get("/spatial-analysis/road-intersections", tags=["spatial-analysis"])
def road_intersections(flood_canonical_id: str | None = None, limit: int = Query(500, le=5000)):
    from backend.database.postgres.repository import road_flood_intersections
    return jsonable(road_flood_intersections(flood_canonical_id, limit))


@router.get("/spatial-analysis/population-overlap", tags=["spatial-analysis"])
def population_overlap(limit: int = Query(500, le=5000)):
    from backend.database.postgres.repository import population_overlap as po
    return jsonable(po(limit))


@router.get("/spatial-analysis/facilities-by-area", tags=["spatial-analysis"])
def facilities_by_area():
    from backend.database.postgres.repository import facility_counts_by_area
    return jsonable(facility_counts_by_area())


@router.get("/spatial-analysis/accessibility", tags=["spatial-analysis"])
def accessibility(limit: int = Query(500, le=5000)):
    from backend.database.postgres.connection import query
    return jsonable(query("""SELECT a.*, f.name, f.facility_type FROM analytics.accessibility a
                             JOIN core.facilities f ON f.canonical_id=a.facility_canonical_id
                             ORDER BY a.exposed_fraction DESC NULLS LAST LIMIT %s""", (limit,)))


@router.get("/stations", tags=["water-observations"])
def stations():
    from backend.database.postgres.repository import stations as rs
    return jsonable(rs())


# ------------------------------------------------------------ MongoDB
@router.get("/flood-events", tags=["flood-events"])
def flood_events(event_type: str | None = None, start: datetime | None = None, end: datetime | None = None,
                 state: str | None = None, county: str | None = None, min_damage: float | None = Query(None, ge=0),
                 text: str | None = Query(None, max_length=200), has_location: bool | None = None, bbox: str | None = None,
                 limit: int = Query(50, ge=1, le=1000), offset: int = Query(0, ge=0)):
    from backend.database.mongodb.repository import search
    return jsonable(search(limit, offset, event_type=event_type, start=start, end=end, state=state, county=county,
                           min_damage=min_damage, text=text, has_location=has_location, bbox=parse_bbox(bbox)))


@router.get("/flood-events/{doc_id}", tags=["flood-events"])
def flood_event(doc_id: str):
    from backend.database.mongodb.repository import get
    d = get(doc_id)
    if not d:
        raise HTTPException(404, "event not found")
    return jsonable(d)


@router.get("/mongo/stats", tags=["mongo"])
def mongo_stats():
    from backend.database.mongodb.repository import collection_stats, index_info, stats
    return jsonable({"aggregates": stats(), "collection": collection_stats(), "indexes": index_info()})


@router.get("/mongo/quality", tags=["mongo"])
def mongo_quality():
    from backend.database.mongodb.repository import quality_report
    return jsonable(quality_report())


# ------------------------------------------------------------ InfluxDB
@router.get("/influx/catalog", tags=["influx"])
def influx_catalog():
    from backend.database.influxdb.repository import catalog
    return catalog()


@router.get("/water-observations", tags=["water-observations"])
def water_observations(site_id: list[str] | None = Query(None), parameter_code: str | None = None,
                       start: datetime | None = None, stop: datetime | None = None, window: str | None = None,
                       fn: str = "mean", limit: int = Query(20000, le=200000)):
    from backend.database.influxdb.repository import series
    return jsonable(series(site_id, parameter_code, start, stop, window, fn, limit))


@router.get("/water-observations/summary", tags=["water-observations"])
def water_summary(site_id: list[str] | None = Query(None), parameter_code: str | None = None,
                  start: datetime | None = None, stop: datetime | None = None):
    from backend.database.influxdb.repository import summary
    return jsonable(summary(site_id, parameter_code, start, stop))


@router.get("/water-observations/gaps", tags=["water-observations"])
def water_gaps(site_id: str, parameter_code: str, start: datetime | None = None, stop: datetime | None = None,
               expected_interval_min: int = Query(15, ge=1, le=1440)):
    from backend.database.influxdb.repository import gaps
    return jsonable(gaps(site_id, parameter_code, start, stop, expected_interval_min))


@router.get("/water-observations/parameters", tags=["water-observations"])
def parameters():
    from config.settings import datasets_cfg
    return datasets_cfg()["usgs"]["parameters"]


# ------------------------------------------------------------ Neo4j
@router.get("/neo4j/stats", tags=["neo4j"])
def neo_stats():
    from backend.graph.queries import stats
    return jsonable(stats())


@router.get("/neo4j/flood-to-facilities", tags=["neo4j"])
def neo_flood_facilities(flood_area_id: str | None = None, event_id: str | None = None, limit: int = Query(200, le=2000)):
    from backend.graph.queries import flood_to_facilities
    return jsonable(flood_to_facilities(flood_area_id, event_id, limit))


@router.get("/neo4j/traverse", tags=["neo4j"])
def neo_traverse(start_id: str, depth: int = Query(3, ge=1, le=5), limit: int = Query(200, le=2000)):
    from backend.graph.queries import multi_hop
    return jsonable(multi_hop(start_id, depth, limit))


@router.get("/neo4j/neighborhood", tags=["neo4j"])
def neo_neighborhood(node_id: str, depth: int = Query(1, ge=1, le=3), limit: int = Query(150, le=1000)):
    from backend.graph.queries import neighborhood
    return jsonable(neighborhood(node_id, depth, limit))


@router.get("/neo4j/dependency/{facility_id:path}", tags=["neo4j"])
def neo_dependency(facility_id: str):
    from backend.graph.queries import dependency_paths
    return jsonable(dependency_paths(facility_id))


@router.get("/neo4j/multi-exposure", tags=["neo4j"])
def neo_multi(min_paths: int = Query(2, ge=1, le=100), limit: int = Query(100, le=1000)):
    from backend.graph.queries import facilities_multi_exposure
    return jsonable(facilities_multi_exposure(min_paths, limit))


@router.get("/neo4j/node", tags=["neo4j"])
def neo_node(canonical_id: str):
    from backend.graph.queries import find_node
    rows = find_node(canonical_id)
    if not rows:
        raise HTTPException(404, "node not found")
    return jsonable(rows)


@router.get("/neo4j/consistency", tags=["neo4j"])
def neo_consistency():
    from backend.graph.queries import consistency_check
    return jsonable(consistency_check())
