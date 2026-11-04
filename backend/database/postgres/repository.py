"""Read-side PostGIS queries for the API and dashboard (parameterized, bounded, timed)."""
from __future__ import annotations

import json
import time
from typing import Any

from backend.database.postgres.connection import query

MAX_LIMIT = 5000


def _lim(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def timed(sql: str, params: Any = None) -> dict:
    t = time.perf_counter()
    rows = query(sql, params)
    return {"rows": rows, "elapsed_ms": round((time.perf_counter() - t) * 1000, 2), "count": len(rows)}


def counts() -> dict:
    r = query("""SELECT
        (SELECT count(*) FROM core.roads) roads,
        (SELECT count(*) FROM core.facilities WHERE duplicate_of IS NULL) facilities,
        (SELECT count(*) FROM core.facilities WHERE facility_type='hospital' AND duplicate_of IS NULL) hospitals,
        (SELECT count(*) FROM core.facilities WHERE facility_type IN ('shelter','shelter_unverified') AND duplicate_of IS NULL) shelters,
        (SELECT count(*) FROM core.population_estimates) population_estimates,
        (SELECT count(*) FROM core.population_areas) population_areas_with_geometry,
        (SELECT count(*) FROM core.boundaries) boundaries,
        (SELECT count(*) FROM core.flood_extents) flood_extents,
        (SELECT count(*) FROM core.flood_extents WHERE in_study_area) flood_extents_in_study_area,
        (SELECT count(*) FROM core.monitoring_stations) stations,
        (SELECT count(*) FROM core.monitoring_stations WHERE geom IS NOT NULL) stations_with_coordinates,
        (SELECT count(DISTINCT road_canonical_id) FROM analytics.road_exposure) exposed_roads,
        (SELECT count(DISTINCT facility_canonical_id) FROM analytics.facility_exposure) exposed_facilities,
        (SELECT sum(estimated_exposed_population) FROM analytics.population_exposure) estimated_exposed_population""")
    return r[0] if r else {}


def roads(q: str | None, mtfcc: str | None, bbox: list[float] | None, exposed_only: bool, limit: int, offset: int) -> dict:
    where, params = ["TRUE"], []
    if q:
        where.append("r.fullname ILIKE %s"); params.append(f"%{q}%")
    if mtfcc:
        where.append("r.mtfcc = %s"); params.append(mtfcc)
    if bbox:
        where.append("r.geom && ST_MakeEnvelope(%s,%s,%s,%s,4326)"); params.extend(bbox)
    if exposed_only:
        where.append("EXISTS (SELECT 1 FROM analytics.road_exposure e WHERE e.road_canonical_id=r.canonical_id)")
    sql = f"""SELECT r.canonical_id, r.linearid, r.fullname, r.rttyp, r.mtfcc, round(r.length_m::numeric,1) length_m,
                     (SELECT round(sum(e.intersect_length_m)::numeric,1) FROM analytics.road_exposure e
                       WHERE e.road_canonical_id=r.canonical_id) exposed_length_m,
                     ST_AsGeoJSON(r.geom, 6)::json geometry
              FROM core.roads r WHERE {' AND '.join(where)} ORDER BY r.road_id LIMIT %s OFFSET %s"""
    return timed(sql, params + [_lim(limit), max(0, offset)])


def facilities(ftype: str | None, q: str | None, bbox: list[float] | None, limit: int, offset: int) -> dict:
    where, params = ["f.duplicate_of IS NULL"], []
    if ftype:
        where.append("f.facility_type = %s"); params.append(ftype)
    if q:
        where.append("f.name ILIKE %s"); params.append(f"%{q}%")
    if bbox:
        where.append("f.geom && ST_MakeEnvelope(%s,%s,%s,%s,4326)"); params.extend(bbox)
    sql = f"""SELECT f.canonical_id, f.source_id, f.facility_type, f.name, f.capacity,
                     ST_X(f.geom) lon, ST_Y(f.geom) lat, f.properties,
                     (SELECT min(e.distance_m) FROM analytics.facility_exposure e
                       WHERE e.facility_canonical_id=f.canonical_id) nearest_flood_evidence_m,
                     (SELECT bool_or(e.within_extent) FROM analytics.facility_exposure e
                       WHERE e.facility_canonical_id=f.canonical_id) within_flood_evidence
              FROM core.facilities f WHERE {' AND '.join(where)} ORDER BY f.facility_type, f.name NULLS LAST
              LIMIT %s OFFSET %s"""
    return timed(sql, params + [_lim(limit), max(0, offset)])


def population(limit: int, offset: int) -> dict:
    return timed("""SELECT p.geo_id, p.geoid, p.summary_level, p.name, p.total_population, p.moe,
                           p.estimate_annotation, p.acs_vintage,
                           (b.geoid IS NOT NULL) has_geometry,
                           CASE WHEN b.geom IS NOT NULL THEN ST_AsGeoJSON(ST_SimplifyPreserveTopology(b.geom,0.0005),6)::json END geometry
                    FROM core.population_estimates p LEFT JOIN core.boundaries b ON b.geoid=p.geoid
                    ORDER BY p.geoid LIMIT %s OFFSET %s""", (_lim(limit), max(0, offset)))


def flood_extents(in_study_area: bool | None, extent_type: str | None, limit: int, offset: int) -> dict:
    where, params = ["TRUE"], []
    if in_study_area is not None:
        where.append("in_study_area = %s"); params.append(in_study_area)
    if extent_type:
        where.append("extent_type = %s"); params.append(extent_type)
    return timed(f"""SELECT canonical_id, extent_type, event_canonical_id, source_ref, confidence, derivation,
                            valid_from, valid_to, in_study_area, round(area_m2::numeric,0) area_m2,
                            ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.00005), 6)::json geometry
                     FROM core.flood_extents WHERE {' AND '.join(where)} ORDER BY flood_area_id
                     LIMIT %s OFFSET %s""", params + [_lim(limit), max(0, offset)])


def stations() -> dict:
    return timed("""SELECT site_id, canonical_id, name, parameters,
                           CASE WHEN geom IS NOT NULL THEN ST_X(geom) END lon,
                           CASE WHEN geom IS NOT NULL THEN ST_Y(geom) END lat
                    FROM core.monitoring_stations ORDER BY site_id""")


def facilities_near(lon: float, lat: float, radius_m: float, limit: int) -> dict:
    return timed("""SELECT canonical_id, facility_type, name,
                           round(ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s,%s),4326)::geography)::numeric,1) distance_m
                    FROM core.facilities
                    WHERE duplicate_of IS NULL AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(%s,%s),4326), %s)
                      AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s,%s),4326)::geography, %s)
                    ORDER BY distance_m LIMIT %s""", (lon, lat, lon, lat, radius_m / 80_000.0, lon, lat, radius_m, _lim(limit)))


def road_flood_intersections(flood_canonical_id: str | None, limit: int) -> dict:
    where, params = ["TRUE"], []
    if flood_canonical_id:
        where.append("e.flood_canonical_id = %s"); params.append(flood_canonical_id)
    return timed(f"""SELECT e.road_canonical_id, r.fullname, r.mtfcc, e.flood_canonical_id, f.extent_type,
                            round(e.intersect_length_m::numeric,1) intersect_length_m,
                            round(e.intersect_pct::numeric,2) intersect_pct, e.exposure_class, e.confidence
                     FROM analytics.road_exposure e JOIN core.roads r ON r.canonical_id=e.road_canonical_id
                     JOIN core.flood_extents f ON f.canonical_id=e.flood_canonical_id
                     WHERE {' AND '.join(where)} ORDER BY e.intersect_length_m DESC LIMIT %s""",
                 params + [_lim(limit)])


def population_overlap(limit: int) -> dict:
    return timed("""SELECT pe.geoid, p.name, p.total_population, pe.flood_canonical_id,
                           round(pe.area_fraction::numeric,4) area_fraction,
                           round(pe.estimated_exposed_population::numeric,0) estimated_exposed_population, pe.method
                    FROM analytics.population_exposure pe LEFT JOIN core.population_estimates p ON p.geoid=pe.geoid
                    ORDER BY pe.estimated_exposed_population DESC NULLS LAST LIMIT %s""", (_lim(limit),))


def facility_counts_by_area() -> dict:
    """Relational join + aggregation: facilities and population by population area (slide 16)."""
    return timed("""SELECT pa.geoid, pa.name, pa.total_population,
                           count(f.canonical_id) FILTER (WHERE f.facility_type='hospital') hospitals,
                           count(f.canonical_id) FILTER (WHERE f.facility_type IN ('shelter','shelter_unverified')) shelters,
                           count(f.canonical_id) facilities_total
                    FROM core.population_areas pa
                    LEFT JOIN analytics.facility_population_area fpa ON fpa.geoid = pa.geoid
                    LEFT JOIN core.facilities f ON f.canonical_id = fpa.facility_canonical_id
                    GROUP BY pa.geoid, pa.name, pa.total_population ORDER BY facilities_total DESC LIMIT 500""")


def index_status() -> list[dict]:
    return query("""SELECT schemaname, tablename, indexname, indexdef
                    FROM pg_indexes WHERE schemaname IN ('core','analytics','integ','bench') ORDER BY 1,2,3""")


EXPLAIN_WORKLOADS = {
    "facility_flood_dwithin": """SELECT fa.canonical_id FROM core.facilities fa JOIN core.flood_extents f
        ON fa.geom && ST_Expand(f.geom, 0.025) AND ST_DWithin(fa.geom::geography, f.geom::geography, 2000)
        WHERE f.in_study_area""",
    "road_flood_intersects": """SELECT r.canonical_id FROM core.roads r JOIN core.flood_extents f
        ON ST_Intersects(r.geom, f.geom) WHERE f.in_study_area""",
    "facility_bbox_lookup": """SELECT canonical_id FROM core.facilities
        WHERE geom && ST_MakeEnvelope(-95.5,29.6,-95.2,29.9,4326)""",
}


def explain(workload: str) -> dict:
    if workload not in EXPLAIN_WORKLOADS:
        raise KeyError(workload)
    rows = query("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + EXPLAIN_WORKLOADS[workload])
    plan = rows[0]["QUERY PLAN"]
    if isinstance(plan, str):
        plan = json.loads(plan)
    return {"workload": workload, "sql": EXPLAIN_WORKLOADS[workload], "plan": plan}


def table_sizes() -> list[dict]:
    return query("""SELECT n.nspname || '.' || c.relname AS table_name,
                           pg_total_relation_size(c.oid) AS total_bytes, c.reltuples::bigint AS approx_rows
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE c.relkind='r' AND n.nspname IN ('core','analytics','integ','bench','quality')
                    ORDER BY total_bytes DESC""")
