"""Build / incrementally update the Neo4j relationship graph from evidence held in PostGIS
(and MongoDB/InfluxDB-derived links registered in PostGIS by the integration engine).

Only evidence-supported relationships are created:
  (StormEvent)-[:ASSOCIATED_WITH]->(FloodArea)        flood_extents.event_canonical_id (derivation rule)
  (FloodArea)-[:INTERSECTS]->(Road)                    analytics.road_exposure (geometric exposure)
  (FloodArea)-[:AFFECTS]->(Facility)                   analytics.facility_exposure (within / buffer distance)
  (Road)-[:PROVIDES_ACCESS_TO]->(Facility)             analytics.facility_access_roads (candidate access)
  (Road)-[:CONNECTS_TO]->(Road)                        shared TIGER endpoints (topology), relevant roads only
  (FloodArea)-[:EXPOSES]->(PopulationArea)             analytics.population_exposure (area-weighted estimate)
  (Facility)-[:LOCATED_IN]->(PopulationArea)           point-in-polygon containment
  (StormEvent)-[:OBSERVED_AT]->(Station)               analytics.event_station_links (temporal [+spatial] match)
NOT created: Facility-[:SERVES]->PopulationArea. No service-catchment data exists in the supplied sources;
containment is not service. The gap is reported in the graph status.

Every relationship carries: derivation, confidence, sync_run_id, synced_at. Relationships of a derived
type not refreshed by the current run are removed (incremental cleanup, no full graph wipe)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from config.settings import database_cfg
from backend.core.logging_setup import get_logger
from backend.database.neo4j.connection import driver, initialize
from backend.database.postgres.connection import conn, query
from backend.ingestion.tracking import RunTracker

log = get_logger(__name__)

DERIVED_RELS = ["ASSOCIATED_WITH", "INTERSECTS", "AFFECTS", "PROVIDES_ACCESS_TO", "CONNECTS_TO", "EXPOSES",
                "LOCATED_IN", "OBSERVED_AT"]


def _batched(session, cypher: str, rows: list[dict], size: int) -> int:
    n = 0
    for i in range(0, len(rows), size):
        chunk = rows[i:i + size]
        session.execute_write(lambda tx, c=chunk: tx.run(cypher, rows=c).consume())
        n += len(chunk)
    return n


def node_sets() -> dict[str, list[dict]]:
    return {
        "Facility": query("""SELECT canonical_id, facility_type, name, capacity, ST_X(geom) lon, ST_Y(geom) lat, source_id
                             FROM core.facilities WHERE duplicate_of IS NULL"""),
        "FloodArea": query("""SELECT canonical_id, extent_type, source_ref, confidence, derivation, area_m2,
                                     valid_from::text valid_from, valid_to::text valid_to, event_canonical_id
                              FROM core.flood_extents WHERE in_study_area"""),
        "Road": query("""SELECT DISTINCT r.canonical_id, r.linearid, r.fullname, r.mtfcc, r.length_m
                         FROM core.roads r WHERE r.canonical_id IN (
                           SELECT road_canonical_id FROM analytics.road_exposure
                           UNION SELECT road_canonical_id FROM analytics.facility_access_roads)"""),
        "PopulationArea": query("""SELECT canonical_id, geoid, name, total_population, summary_level
                                   FROM core.population_areas"""),
        "Station": query("""SELECT canonical_id, site_id, name, parameters,
                                   CASE WHEN geom IS NOT NULL THEN ST_X(geom) END lon,
                                   CASE WHEN geom IS NOT NULL THEN ST_Y(geom) END lat FROM core.monitoring_stations"""),
        "StormEvent": query("""SELECT event_canonical_id AS canonical_id, noaa_event_id, event_type,
                                      begin_time_utc::text begin_time_utc, end_time_utc::text end_time_utc
                               FROM integ.event_locations"""),
    }


def relationship_sets() -> dict[str, list[dict]]:
    return {
        "ASSOCIATED_WITH": query("""SELECT event_canonical_id AS src, canonical_id AS dst, confidence,
                                           derivation FROM core.flood_extents
                                    WHERE in_study_area AND event_canonical_id IS NOT NULL"""),
        "INTERSECTS": query("""SELECT flood_canonical_id src, road_canonical_id dst, intersect_length_m length_m,
                                      intersect_pct pct, confidence, derivation, exposure_class
                               FROM analytics.road_exposure"""),
        "AFFECTS": query("""SELECT flood_canonical_id src, facility_canonical_id dst, distance_m, within_extent,
                                   confidence, derivation FROM analytics.facility_exposure"""),
        "PROVIDES_ACCESS_TO": query("""SELECT road_canonical_id src, facility_canonical_id dst, distance_m,
                                              confidence, derivation FROM analytics.facility_access_roads"""),
        "CONNECTS_TO": query("""WITH rel AS (
                                   SELECT road_canonical_id cid FROM analytics.road_exposure
                                   UNION SELECT road_canonical_id FROM analytics.facility_access_roads),
                                 rr AS (SELECT r.canonical_id, r.geom FROM core.roads r JOIN rel ON rel.cid=r.canonical_id)
                                 SELECT a.canonical_id src, b.canonical_id dst, 1.0 confidence,
                                        'shared TIGER line endpoint (ST_Touches)' derivation
                                 FROM rr a JOIN rr b ON a.canonical_id < b.canonical_id AND ST_Touches(a.geom, b.geom)"""),
        "EXPOSES": query("""SELECT pe.flood_canonical_id src, 'uf:population_area:census:' || pe.geoid dst,
                                   pe.estimated_exposed_population, pe.area_fraction, 0.5 confidence, pe.method derivation
                            FROM analytics.population_exposure pe"""),
        "LOCATED_IN": query("""SELECT facility_canonical_id src, 'uf:population_area:census:' || geoid dst,
                                      1.0 confidence, 'ST_Within(facility, population area)' derivation
                               FROM analytics.facility_population_area"""),
        "OBSERVED_AT": query("""SELECT event_canonical_id src, station_canonical_id dst, match_method, distance_m,
                                       peak_value, peak_parameter, peak_percentile, confidence,
                                       match_method AS derivation FROM analytics.event_station_links"""),
    }


REL_ENDPOINTS = {"ASSOCIATED_WITH": ("StormEvent", "FloodArea"), "INTERSECTS": ("FloodArea", "Road"),
                 "AFFECTS": ("FloodArea", "Facility"), "PROVIDES_ACCESS_TO": ("Road", "Facility"),
                 "CONNECTS_TO": ("Road", "Road"), "EXPOSES": ("FloodArea", "PopulationArea"),
                 "LOCATED_IN": ("Facility", "PopulationArea"), "OBSERVED_AT": ("StormEvent", "Station")}


# Relationship types that can legitimately occur more than once between the same two nodes are merged on an
# extra key; otherwise MERGE would collapse them and the later row would overwrite the earlier one.
REL_MERGE_KEYS = {"OBSERVED_AT": "peak_parameter"}   # water level (00065) and discharge (00060) per event-station


def sync_graph() -> dict:
    tracker = RunTracker("graph_sync", "neo4j")
    run_id = tracker.run_id
    now = datetime.now(timezone.utc).isoformat()
    initialize()
    size = database_cfg()["neo4j"]["batch_size"]
    nodes = node_sets()
    rels = relationship_sets()
    with driver().session() as s:
        for label, rows in nodes.items():
            extra = ""
            if label == "Facility":
                extra = ("FOREACH (_ IN CASE WHEN row.facility_type='hospital' THEN [1] ELSE [] END | SET n:Hospital) "
                         "FOREACH (_ IN CASE WHEN row.facility_type IN ['shelter','shelter_unverified'] THEN [1] ELSE [] END | SET n:Shelter)")
            if label == "StormEvent":
                extra = ("FOREACH (_ IN CASE WHEN row.event_type IN ['Flash Flood','Flood','Coastal Flood'] "
                         "THEN [1] ELSE [] END | SET n:FloodEvent)")
            cy = (f"UNWIND $rows AS row MERGE (n:{label} {{canonical_id: row.canonical_id}}) "
                  f"SET n += row, n.sync_run_id = '{run_id}', n.synced_at = '{now}' {extra}")
            tracker.counts[f"nodes_{label}"] = _batched(s, cy, [_clean(r) for r in rows], size)
        for rtype, rows in rels.items():
            a, b = REL_ENDPOINTS[rtype]
            key = REL_MERGE_KEYS.get(rtype)
            pattern = f"[r:{rtype} {{{key}: row.{key}}}]" if key else f"[r:{rtype}]"
            cy = (f"UNWIND $rows AS row MATCH (a:{a} {{canonical_id: row.src}}) MATCH (b:{b} {{canonical_id: row.dst}}) "
                  f"MERGE (a)-{pattern}->(b) SET r += row, r.sync_run_id = '{run_id}', r.synced_at = '{now}' "
                  f"REMOVE r.src, r.dst")
            tracker.counts[f"rels_{rtype}"] = _batched(s, cy, [_clean(r) for r in rows], size)
        # incremental cleanup of derived relationships no longer supported by current evidence
        removed = 0
        for rtype in DERIVED_RELS:
            res = s.run(f"MATCH ()-[r:{rtype}]->() WHERE r.sync_run_id <> $rid WITH r LIMIT 100000 DELETE r "
                        f"RETURN count(*) AS n", rid=run_id).single()
            removed += res["n"] if res else 0
        tracker.counts["stale_relationships_removed"] = removed
    tracker.counts["serves_relationships"] = 0
    tracker.issue("serves_not_created", "Facility-SERVES-PopulationArea not created: no service-catchment evidence")
    _mirror_edges_to_postgres(rels)
    _update_sync_status(run_id, nodes, rels)
    return tracker.finish()


def _clean(r: dict) -> dict:
    out = {}
    for k, v in r.items():
        if v is None:
            continue
        if hasattr(v, "isoformat"):
            v = v.isoformat()
        elif isinstance(v, (list, tuple)):
            v = [str(x) for x in v]
        elif not isinstance(v, (str, int, float, bool)):
            v = float(v) if hasattr(v, "__float__") else str(v)
        out[k] = v
    return out


def _mirror_edges_to_postgres(rels: dict[str, list[dict]]) -> None:
    """Edge list for the SQL single-database traversal alternative (benchmark only)."""
    rows = [(r["src"], r["dst"], t) for t, rs in rels.items() for r in rs]
    with conn() as c, c.cursor() as cur:
        cur.execute("TRUNCATE bench.graph_edges")
        cur.executemany("INSERT INTO bench.graph_edges (src, dst, rel) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", rows)
        c.commit()


def _update_sync_status(run_id: str, nodes: dict, rels: dict) -> None:
    from backend.database.neo4j.connection import run
    with conn() as c, c.cursor() as cur:
        for label, rows in nodes.items():
            dest = run(f"MATCH (n:{label}) RETURN count(n) AS n")[0]["n"]
            cur.execute("""INSERT INTO integ.sync_status (source, destination, entity_type, last_synced_at, source_count,
                           dest_count, last_run_id) VALUES ('postgres','neo4j',%s,now(),%s,%s,%s)
                           ON CONFLICT (source, destination, entity_type) DO UPDATE SET last_synced_at=now(),
                           source_count=EXCLUDED.source_count, dest_count=EXCLUDED.dest_count, last_run_id=EXCLUDED.last_run_id""",
                        (f"node:{label}", len(rows), dest, run_id))
        for rtype, rows in rels.items():
            dest = run(f"MATCH ()-[r:{rtype}]->() RETURN count(r) AS n")[0]["n"]
            cur.execute("""INSERT INTO integ.sync_status (source, destination, entity_type, last_synced_at, source_count,
                           dest_count, last_run_id) VALUES ('postgres','neo4j',%s,now(),%s,%s,%s)
                           ON CONFLICT (source, destination, entity_type) DO UPDATE SET last_synced_at=now(),
                           source_count=EXCLUDED.source_count, dest_count=EXCLUDED.dest_count, last_run_id=EXCLUDED.last_run_id""",
                        (f"rel:{rtype}", len(rows), dest, run_id))
        c.commit()
