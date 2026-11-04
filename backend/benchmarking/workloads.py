"""Benchmark workload definitions (PPT slides 15-20, 23).

Each workload: id, database, category, comparable_group, description, run(ctx) -> rows_returned.
Workloads in the same `comparable_group` answer the SAME logical question on the SAME data
in different stores (e.g. InfluxDB vs. the PostgreSQL single-database alternative); only those
are compared head-to-head. Semantic differences are documented in `semantics_note`."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


@dataclass
class Workload:
    id: str
    database: str
    category: str
    description: str
    run: Callable[[dict], int]
    prepare: Callable[[float], dict] | None = None
    comparable_group: str | None = None
    semantics_note: str = ""
    mutating: bool = False
    default_reps: int | None = None


REGISTRY: dict[str, Workload] = {}


def register(w: Workload) -> Workload:
    REGISTRY[w.id] = w
    return w


# ------------------------------------------------------------------ shared preparation
def _ts_ctx(scale: float) -> dict:
    from backend.database.postgres.connection import query
    r = query("""SELECT min(ts) t0, max(ts) t1, (SELECT site_id FROM bench.water_observations GROUP BY site_id
                 ORDER BY count(*) DESC LIMIT 1) site,
                 (SELECT parameter_code FROM bench.water_observations GROUP BY parameter_code ORDER BY count(*) DESC LIMIT 1) parm
                 FROM bench.water_observations""")[0]
    if r["t0"] is None:
        raise RuntimeError("no observations mirrored in bench.water_observations: ingest USGS data first")
    span = (r["t1"] - r["t0"]) * scale
    return {"start": r["t1"] - span, "stop": r["t1"] + timedelta(seconds=1), "site": r["site"], "parm": r["parm"]}


def _event_ctx(scale: float) -> dict:
    from backend.database.postgres.connection import query
    r = query("""SELECT min((doc->>'begin_time_utc')::timestamptz) t0, max((doc->>'begin_time_utc')::timestamptz) t1,
                        (SELECT doc->>'event_type' FROM bench.storm_event_docs GROUP BY 1 ORDER BY count(*) DESC LIMIT 1) etype
                 FROM bench.storm_event_docs""")[0]
    if r["t0"] is None:
        raise RuntimeError("bench.storm_event_docs empty: run benchmark preparation (mirror events) first")
    return {"start": r["t1"] - (r["t1"] - r["t0"]) * scale, "stop": r["t1"], "etype": r["etype"]}


def _graph_ctx(scale: float) -> dict:
    from backend.database.postgres.connection import query
    fac = query("SELECT dst FROM bench.graph_edges WHERE rel='AFFECTS' GROUP BY dst ORDER BY count(*) DESC LIMIT 1")
    fl = query("SELECT src FROM bench.graph_edges WHERE rel IN ('INTERSECTS','AFFECTS') GROUP BY src ORDER BY count(*) DESC LIMIT 1")
    if not fl:
        raise RuntimeError("no graph edges: run integration (graph sync) first")
    return {"facility": fac[0]["dst"] if fac else None, "flood": fl[0]["src"], "limit": max(1, int(10000 * scale))}


def _pg_count(sql: str, params: Any = None) -> int:
    from backend.database.postgres.connection import query
    return len(query(sql, params))


# ------------------------------------------------------------------ time series: InfluxDB vs PostgreSQL alternative
def _influx_range(ctx):
    from backend.database.influxdb.repository import series
    return series([ctx["site"]], ctx["parm"], ctx["start"], ctx["stop"], limit=10_000_000)["count"]


def _influx_agg(ctx):
    from backend.database.influxdb.repository import series
    return series([ctx["site"]], ctx["parm"], ctx["start"], ctx["stop"], window="1h", fn="mean", limit=10_000_000)["count"]


def _influx_all_sites_agg(ctx):
    from backend.database.influxdb.repository import series
    return series(None, ctx["parm"], ctx["start"], ctx["stop"], window="1d", fn="max", limit=10_000_000)["count"]


register(Workload("ts_range_influx", "influxdb", "temporal", "Raw time-range retrieval, one station/parameter",
                  _influx_range, _ts_ctx, "ts_range"))
register(Workload("ts_range_pg", "postgres", "temporal", "Same retrieval on PostgreSQL single-store alternative",
                  lambda c: _pg_count("SELECT ts, value FROM bench.water_observations WHERE site_id=%s AND parameter_code=%s "
                                      "AND ts >= %s AND ts < %s ORDER BY ts", (c["site"], c["parm"], c["start"], c["stop"])),
                  _ts_ctx, "ts_range"))
register(Workload("ts_hourly_mean_influx", "influxdb", "temporal", "Hourly mean (aggregateWindow), one station",
                  _influx_agg, _ts_ctx, "ts_hourly_mean",
                  "Flux windows are aligned to epoch; date_bin uses the same origin. Empty windows omitted in both."))
register(Workload("ts_hourly_mean_pg", "postgres", "temporal", "Hourly mean with date_bin on PostgreSQL",
                  lambda c: _pg_count("SELECT date_bin('1 hour', ts, '1970-01-01') b, avg(value) FROM bench.water_observations "
                                      "WHERE site_id=%s AND parameter_code=%s AND ts >= %s AND ts < %s GROUP BY b",
                                      (c["site"], c["parm"], c["start"], c["stop"])), _ts_ctx, "ts_hourly_mean"))
register(Workload("ts_daily_max_all_influx", "influxdb", "temporal", "Daily max across ALL stations",
                  _influx_all_sites_agg, _ts_ctx, "ts_daily_max_all"))
register(Workload("ts_daily_max_all_pg", "postgres", "temporal", "Daily max across all stations on PostgreSQL",
                  lambda c: _pg_count("SELECT site_id, date_bin('1 day', ts, '1970-01-01') b, max(value) FROM bench.water_observations "
                                      "WHERE parameter_code=%s AND ts >= %s AND ts < %s GROUP BY 1,2",
                                      (c["parm"], c["start"], c["stop"])), _ts_ctx, "ts_daily_max_all"))


def _influx_rewrite(ctx):
    """Bulk ingestion throughput: re-write existing points (identical series+timestamp => overwrite, no new data)."""
    from influxdb_client import Point, WritePrecision
    from influxdb_client.client.write_api import SYNCHRONOUS
    from config.settings import get_settings
    from backend.database.influxdb.connection import client, measurement
    from backend.database.postgres.connection import query
    rows = query("SELECT site_id, parameter_code, ts, value FROM bench.water_observations ORDER BY ts DESC LIMIT %s",
                 (ctx["n"],))
    pts = [Point(measurement()).tag("site_id", r["site_id"]).tag("parameter_code", r["parameter_code"])
           .field("value", float(r["value"])).time(r["ts"], WritePrecision.S) for r in rows]
    s = get_settings()
    client().write_api(write_options=SYNCHRONOUS).write(bucket=s.influx_bucket, org=s.influx_org, record=pts)
    return len(pts)


def _ingest_ctx(scale):
    return {"n": max(100, int(50_000 * scale))}


register(Workload("ts_ingest_influx", "influxdb", "ingestion", "Bulk write of N observations (idempotent overwrite)",
                  _influx_rewrite, _ingest_ctx, "ts_ingest",
                  "InfluxDB overwrite of existing points vs. PostgreSQL insert into an unlogged scratch table; "
                  "durability semantics differ and are reported, not hidden.", mutating=True))


def _pg_ingest(ctx):
    from backend.database.postgres.connection import conn
    with conn() as c, c.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS scratch_obs (LIKE bench.water_observations)")
        cur.execute("TRUNCATE scratch_obs")
        cur.execute("INSERT INTO scratch_obs SELECT * FROM bench.water_observations ORDER BY ts DESC LIMIT %s", (ctx["n"],))
        n = cur.rowcount
        c.commit()
    return n


register(Workload("ts_ingest_pg", "postgres", "ingestion", "Bulk insert of N observations (temp table)",
                  _pg_ingest, _ingest_ctx, "ts_ingest", mutating=True))


# ------------------------------------------------------------------ events: MongoDB vs PostgreSQL JSONB alternative
def _mongo_filter(c):
    from backend.database.mongodb.connection import events
    return len(list(events().find({"event_type": c["etype"], "begin_time_utc": {"$gte": c["start"], "$lte": c["stop"]}},
                                  {"raw": 0})))


def _mongo_typeagg(c):
    from backend.database.mongodb.connection import events
    return len(list(events().aggregate([{"$match": {"begin_time_utc": {"$gte": c["start"]}}},
                                        {"$group": {"_id": "$event_type", "n": {"$sum": 1},
                                                    "dmg": {"$sum": {"$ifNull": ["$damage_property_usd", 0]}}}}])))


def _mongo_text(c):
    from backend.database.mongodb.connection import events
    return len(list(events().find({"$text": {"$search": "road flooding water"}}, {"_id": 1})))


register(Workload("ev_filter_mongo", "mongodb", "document", "Filter events by type and time range", _mongo_filter,
                  _event_ctx, "ev_filter"))
register(Workload("ev_filter_pg", "postgres", "document", "Same filter on JSONB documents (expression indexes)",
                  lambda c: _pg_count("SELECT doc FROM bench.storm_event_docs WHERE doc->>'event_type'=%s AND "
                                      "(doc->>'begin_time_utc') >= %s AND (doc->>'begin_time_utc') <= %s",
                                      (c["etype"], c["start"].isoformat(), c["stop"].isoformat())), _event_ctx, "ev_filter",
                  "ISO-8601 UTC strings compare lexicographically in the same order as timestamps."))
register(Workload("ev_type_agg_mongo", "mongodb", "document", "Count + damage by event type", _mongo_typeagg, _event_ctx,
                  "ev_type_agg"))
register(Workload("ev_type_agg_pg", "postgres", "document", "Count + damage by event type on JSONB",
                  lambda c: _pg_count("SELECT doc->>'event_type', count(*), sum(coalesce((doc->>'damage_property_usd')::float,0)) "
                                      "FROM bench.storm_event_docs WHERE (doc->>'begin_time_utc') >= %s GROUP BY 1",
                                      (c["start"].isoformat(),)), _event_ctx, "ev_type_agg"))
register(Workload("ev_text_mongo", "mongodb", "document", "Narrative full-text search", _mongo_text, _event_ctx, "ev_text",
                  "MongoDB text index (stemmed, OR semantics) vs PostgreSQL to_tsvector/plainto_tsquery (AND semantics): "
                  "result sets can differ; latency only, not result equality."))
register(Workload("ev_text_pg", "postgres", "document", "Narrative full-text search (tsvector, unindexed)",
                  lambda c: _pg_count("SELECT doc_id FROM bench.storm_event_docs WHERE to_tsvector('english', "
                                      "coalesce(doc->>'event_narrative','')) @@ plainto_tsquery('english','road flooding water')"),
                  _event_ctx, "ev_text"))


def _mongo_insert(c):
    from backend.database.mongodb.connection import db, events
    docs = list(events().find({}, {"_id": 0}).limit(c["n"]))
    scratch = db()["bench_scratch"]
    scratch.drop()
    if docs:
        scratch.insert_many(docs, ordered=False)
    return len(docs)


register(Workload("ev_insert_mongo", "mongodb", "ingestion", "Insert N event documents into scratch collection",
                  _mongo_insert, lambda s: {"n": max(50, int(5000 * s))}, "ev_insert", mutating=True))
register(Workload("ev_insert_pg", "postgres", "ingestion", "Insert N JSONB documents into temp table",
                  lambda c: _pg_jsonb_insert(c), lambda s: {"n": max(50, int(5000 * s))}, "ev_insert", mutating=True))


def _pg_jsonb_insert(c):
    from backend.database.postgres.connection import conn
    with conn() as cn, cn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS scratch_docs (doc_id TEXT, doc JSONB)")
        cur.execute("TRUNCATE scratch_docs")
        cur.execute("INSERT INTO scratch_docs SELECT * FROM bench.storm_event_docs LIMIT %s", (c["n"],))
        n = cur.rowcount
        cn.commit()
    return n


# ------------------------------------------------------------------ spatial (PostGIS only: the natural fit)
_SPATIAL = {
    "sp_indexed_lookup": ("Indexed relational lookup by canonical id",
                          "SELECT * FROM core.facilities WHERE canonical_id = (SELECT canonical_id FROM core.facilities LIMIT 1)"),
    "sp_infra_join": ("Facility x access-road relational join",
                      "SELECT f.name, r.fullname FROM core.facilities f JOIN analytics.facility_access_roads a "
                      "ON a.facility_canonical_id=f.canonical_id JOIN core.roads r ON r.canonical_id=a.road_canonical_id"),
    "sp_flood_road_intersection": ("Flood-road ST_Intersects + intersection length",
                                   "SELECT r.canonical_id, ST_Length(ST_Intersection(r.geom,f.geom)::geography) FROM core.roads r "
                                   "JOIN core.flood_extents f ON ST_Intersects(r.geom,f.geom) WHERE f.in_study_area"),
    "sp_distance_filter": ("Facilities within 2 km of flood evidence (ST_DWithin geography)",
                           "SELECT DISTINCT fa.canonical_id FROM core.facilities fa JOIN core.flood_extents f "
                           "ON fa.geom && ST_Expand(f.geom, 0.025) AND ST_DWithin(fa.geom::geography, f.geom::geography, 2000) "
                           "WHERE f.in_study_area"),
    "sp_population_agg": ("Population and facility counts by area (join + aggregation)",
                          "SELECT p.geoid, p.total_population, count(f.canonical_id) FROM core.population_estimates p "
                          "LEFT JOIN analytics.facility_population_area fpa ON fpa.geoid=p.geoid "
                          "LEFT JOIN core.facilities f ON f.canonical_id=fpa.facility_canonical_id GROUP BY 1,2"),
    "sp_bbox_window": ("Bounding-box window query on roads (GiST)",
                       "SELECT canonical_id FROM core.roads WHERE geom && ST_MakeEnvelope(-95.5,29.6,-95.2,29.9,4326)"),
}
for _id, (_desc, _sql) in _SPATIAL.items():
    register(Workload(_id, "postgres", "spatial", _desc, (lambda s: (lambda c: _pg_count(s)))(_sql)))


# ------------------------------------------------------------------ traversal: Neo4j vs PostgreSQL recursive SQL
def _neo(cy):
    def f(c):
        from backend.database.neo4j.connection import run
        return len(run(cy, **c))
    return f


register(Workload("gr_single_hop_neo4j", "neo4j", "graph", "Single hop: flood area -> affected facilities",
                  _neo("MATCH (:FloodArea {canonical_id:$flood})-[:AFFECTS]->(f:Facility) RETURN f.canonical_id"),
                  _graph_ctx, "gr_single_hop"))
register(Workload("gr_single_hop_pg", "postgres", "graph", "Single hop on edge table",
                  lambda c: _pg_count("SELECT dst FROM bench.graph_edges WHERE src=%s AND rel='AFFECTS'", (c["flood"],)),
                  _graph_ctx, "gr_single_hop"))
register(Workload("gr_flood_road_facility_neo4j", "neo4j", "graph", "3-node path flood -> road -> facility",
                  _neo("MATCH (:FloodArea {canonical_id:$flood})-[:INTERSECTS]->(r:Road)-[:PROVIDES_ACCESS_TO]->(f:Facility) "
                       "RETURN DISTINCT f.canonical_id LIMIT $limit"), _graph_ctx, "gr_two_hop"))
register(Workload("gr_flood_road_facility_pg", "postgres", "graph", "Same 2-hop path via self-join",
                  lambda c: _pg_count("SELECT DISTINCT e2.dst FROM bench.graph_edges e1 JOIN bench.graph_edges e2 "
                                      "ON e2.src=e1.dst AND e2.rel='PROVIDES_ACCESS_TO' WHERE e1.src=%s AND e1.rel='INTERSECTS' "
                                      "LIMIT %s", (c["flood"], c["limit"])), _graph_ctx, "gr_two_hop"))
register(Workload("gr_multi_hop_neo4j", "neo4j", "graph", "Variable-length traversal (1..4 hops, undirected)",
                  _neo("MATCH (s {canonical_id:$flood})-[*1..4]-(t) RETURN DISTINCT t.canonical_id LIMIT $limit"),
                  _graph_ctx, "gr_multi_hop",
                  "Both return distinct nodes reachable within 4 undirected hops."))
register(Workload("gr_multi_hop_pg", "postgres", "graph", "Recursive CTE traversal (1..4 hops, undirected)",
                  lambda c: _pg_count("""WITH RECURSIVE und AS (SELECT src a, dst b FROM bench.graph_edges
                                                         UNION ALL SELECT dst, src FROM bench.graph_edges),
                                         walk(node, depth) AS (SELECT %s::text, 0 UNION
                                           SELECT u.b, w.depth+1 FROM walk w JOIN und u ON u.a=w.node WHERE w.depth < 4)
                                         SELECT DISTINCT node FROM walk WHERE depth > 0 LIMIT %s""", (c["flood"], c["limit"])),
                  _graph_ctx, "gr_multi_hop"))
register(Workload("gr_rel_aggregation_neo4j", "neo4j", "graph", "Facilities ranked by count of incoming flood paths",
                  _neo("MATCH (fa:FloodArea)-[*1..2]->(f:Facility) RETURN f.canonical_id, count(DISTINCT fa) AS n "
                       "ORDER BY n DESC LIMIT $limit"), _graph_ctx, "gr_rel_agg"))
register(Workload("gr_rel_aggregation_pg", "postgres", "graph", "Same aggregation via union of 1- and 2-hop joins",
                  lambda c: _pg_count("""SELECT f, count(DISTINCT fa) n FROM (
                                           SELECT src fa, dst f FROM bench.graph_edges WHERE rel='AFFECTS'
                                           UNION ALL SELECT e1.src, e2.dst FROM bench.graph_edges e1 JOIN bench.graph_edges e2
                                             ON e2.src=e1.dst AND e2.rel='PROVIDES_ACCESS_TO' WHERE e1.rel='INTERSECTS') x
                                         GROUP BY f ORDER BY n DESC LIMIT %s""", (c["limit"],)), _graph_ctx, "gr_rel_agg"))


# ------------------------------------------------------------------ integration workloads (overhead)
def _integ(steps):
    def f(c):
        from backend.integration.engine import run_integration
        r = run_integration(steps)
        if r["status"] == "failed" or r["counts"].get("failed"):
            raise RuntimeError(f"integration steps {steps} failed: {r['step_results']}")
        return sum(v for k, v in r["counts"].items() if k in ("loaded", "event_station_links") and isinstance(v, int))
    return f


register(Workload("int_event_sync", "integration", "integration", "Mongo -> PostGIS event sync + spatial evidence",
                  _integ(["sync_events"]), mutating=True, default_reps=3))
register(Workload("int_temporal_alignment", "integration", "integration", "Mongo x Influx temporal alignment",
                  _integ(["temporal_alignment"]), mutating=True, default_reps=3))
register(Workload("int_spatial_derivation", "integration", "integration", "PostGIS derived relationships",
                  _integ(["spatial_derivation"]), mutating=True, default_reps=3))
register(Workload("int_graph_sync", "integration", "integration", "PostGIS -> Neo4j incremental graph sync",
                  _integ(["graph_sync"]), mutating=True, default_reps=3))
register(Workload("int_full_pipeline", "integration", "integration", "Full cross-model integration pipeline",
                  _integ(None), mutating=True, default_reps=3))
