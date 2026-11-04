"""Cross-model integration engine (PPT slide 22, stage 3: canonical IDs, spatial matching,
temporal alignment, derived relationships).

Cross-database transactions do not exist across PostgreSQL / MongoDB / InfluxDB / Neo4j, so the engine
uses an EVENTUAL-CONSISTENCY strategy:
  1. each step is idempotent (deterministic ids, upserts, MERGE) and can be re-run safely;
  2. each step is retried with exponential backoff; persistent failures go to integ.integration_errors;
  3. a step failure does not abort independent later steps (marked 'partial');
  4. a reconciliation step compares counts across stores and records discrepancies;
  5. integ.sync_status records per-destination freshness (synchronization lag).
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from pyproj import Transformer
from shapely.geometry import LineString, Point, mapping
from shapely.ops import transform as stransform
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import datasets_cfg
from backend.core.logging_setup import get_logger
from backend.database.postgres.connection import conn, query
from backend.ingestion.tracking import RunTracker
from backend.utils.ids import canonical_id

log = get_logger(__name__)


def _icfg() -> dict:
    return datasets_cfg()["integration"]


def _with_retry(fn: Callable[[], Any]) -> Any:
    attempts = _icfg().get("retry_attempts", 3)
    return retry(stop=stop_after_attempt(attempts), wait=wait_exponential(multiplier=0.5, max=10), reraise=True)(fn)()


# ------------------------------------------------------------------ step 1: events Mongo -> PostGIS
def reported_buffer(lon: float, lat: float, end: tuple[float, float] | None, radius_m: float):
    """Buffer around the NOAA begin point (or begin-end segment) in metres, returned in EPSG:4326."""
    epsg = datasets_cfg()["crs"]["analysis_epsg"]
    fwd = Transformer.from_crs(4326, epsg, always_xy=True).transform
    inv = Transformer.from_crs(epsg, 4326, always_xy=True).transform
    g = Point(lon, lat) if end is None else LineString([(lon, lat), end])
    return stransform(inv, stransform(fwd, g).buffer(radius_m, quad_segs=16))


def sync_events(tracker: RunTracker) -> dict:
    from backend.database.mongodb.repository import flood_events_for_integration
    cfg = datasets_cfg()
    types = cfg["noaa"]["flood_event_types"]
    docs = _with_retry(lambda: flood_events_for_integration(types))
    tracker.counts["mongo_flood_events"] = len(docs)
    fe = cfg["flood_evidence"]
    loc_rows, extents = [], []
    for d in docs:
        loc = d.get("location")
        end = d.get("end_location")
        b = Point(*loc["coordinates"]).wkb if loc else None
        e = Point(*end["coordinates"]).wkb if end else None
        loc_rows.append((d["_id"], d["event_id"], d.get("event_type"), d.get("begin_time_utc"), d.get("end_time_utc"), b, e))
        if loc and d.get("event_type") in ("Flash Flood", "Flood", "Coastal Flood", "Heavy Rain"):
            geom = reported_buffer(loc["coordinates"][0], loc["coordinates"][1],
                                   tuple(end["coordinates"]) if end else None, fe["reported_location_buffer_m"])
            extents.append({"canonical_id": canonical_id("flood_area", "noaa", f"{d['event_id']}-buffer"),
                            "extent_type": "reported_location_buffer", "event_canonical_id": d["_id"],
                            "source_ref": f"NOAA EVENT_ID {d['event_id']}", "confidence": fe["reported_location_confidence"],
                            "derivation": f"{fe['reported_location_buffer_m']} m buffer around NOAA reported "
                                          f"{'begin-end segment' if end else 'begin point'} (not a mapped inundation extent)",
                            "valid_from": d.get("begin_time_utc"), "valid_to": d.get("end_time_utc"), "geom": geom})
        elif not loc:
            tracker.issue("event_without_location", "flood event has no coordinates: no spatial evidence derived")
    with conn() as c, c.cursor() as cur:
        cur.executemany("""INSERT INTO integ.event_locations (event_canonical_id, noaa_event_id, event_type, begin_time_utc,
                end_time_utc, begin_geom, end_geom)
            VALUES (%s,%s,%s,%s,%s, ST_SetSRID(ST_GeomFromWKB(%s),4326), ST_SetSRID(ST_GeomFromWKB(%s),4326))
            ON CONFLICT (event_canonical_id) DO UPDATE SET event_type=EXCLUDED.event_type, begin_time_utc=EXCLUDED.begin_time_utc,
              end_time_utc=EXCLUDED.end_time_utc, begin_geom=EXCLUDED.begin_geom, end_geom=EXCLUDED.end_geom, synced_at=now()""",
                        loc_rows)
        cur.executemany("""INSERT INTO integ.canonical_entities (canonical_id, entity_type, source_system, source_id, home_database, geom)
            VALUES (%s,'storm_event','noaa',%s,'mongodb', ST_SetSRID(ST_GeomFromWKB(%s),4326))
            ON CONFLICT (canonical_id) DO UPDATE SET last_seen=now(), geom=EXCLUDED.geom""",
                        [(r[0], r[1], r[5]) for r in loc_rows])
        cur.execute("""INSERT INTO integ.sync_status (source, destination, entity_type, last_synced_at, source_count, dest_count, last_run_id)
            VALUES ('mongodb','postgres','storm_event',now(),%s,(SELECT count(*) FROM integ.event_locations),%s)
            ON CONFLICT (source, destination, entity_type) DO UPDATE SET last_synced_at=now(),
              source_count=EXCLUDED.source_count, dest_count=EXCLUDED.dest_count, last_run_id=EXCLUDED.last_run_id""",
                    (len(docs), tracker.run_id))
        c.commit()
    from backend.ingestion.postgres_ingest import upsert_flood_extents
    n_ext = upsert_flood_extents(extents, tracker)
    tracker.counts["reported_location_extents"] = n_ext
    return {"events": len(loc_rows), "reported_extents": n_ext}


# ------------------------------------------------------------------ step 2: temporal alignment (Mongo x Influx)
def align_events_with_observations(tracker: RunTracker) -> dict:
    from backend.database.influxdb import repository as irepo
    ic = _icfg()
    events = query("""SELECT event_canonical_id, begin_time_utc, end_time_utc, begin_geom IS NOT NULL has_geom,
                             ST_X(begin_geom) lon, ST_Y(begin_geom) lat FROM integ.event_locations
                      WHERE begin_time_utc IS NOT NULL AND event_type = ANY(%s)""",
                   (datasets_cfg()["noaa"]["flood_event_types"],))
    stations = query("""SELECT site_id, canonical_id, parameters, geom IS NOT NULL has_geom,
                               ST_X(geom) lon, ST_Y(geom) lat FROM core.monitoring_stations""")
    if not events or not stations:
        tracker.issue("alignment_skipped", f"events={len(events)} stations={len(stations)}: nothing to align")
        return {"links": 0}
    pre, post = timedelta(hours=ic["temporal_pre_hours"]), timedelta(hours=ic["temporal_post_hours"])
    rows = []
    from pyproj import Geod
    geod = Geod(ellps="WGS84")
    for ev in events:
        start = ev["begin_time_utc"] - pre
        stop = (ev["end_time_utc"] or ev["begin_time_utc"]) + post
        for st in stations:
            if ev["has_geom"] and st["has_geom"]:
                _, _, dist = geod.inv(ev["lon"], ev["lat"], st["lon"], st["lat"])
                if dist > ic["spatial_tolerance_m"]:
                    continue
                method, conf = "spatial_temporal", ic["spatial_match_confidence"]
            else:
                dist, method, conf = None, "county_scope_temporal", ic["county_scope_confidence"]
            for parm in ic["severity_parameters"]:
                if parm not in (st["parameters"] or []):
                    continue
                try:
                    peak = _with_retry(lambda: irepo.peak_in_window(st["site_id"], parm, start, stop))
                    if not peak:
                        continue
                    pct = _with_retry(lambda: irepo.percentile_of(st["site_id"], parm, peak["peak"]))
                except Exception as exc:
                    tracker.reject(f"{ev['event_canonical_id']}|{st['site_id']}|{parm}", "influx_query_error", str(exc))
                    continue
                rows.append((ev["event_canonical_id"], st["canonical_id"], method, dist, start, stop, peak["peak"],
                             parm, pct, peak["n"], conf))
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM analytics.event_station_links")
        cur.executemany("""INSERT INTO analytics.event_station_links (event_canonical_id, station_canonical_id, match_method,
                distance_m, window_start, window_end, peak_value, peak_parameter, peak_percentile, n_observations, confidence)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", rows)
        c.commit()
    tracker.counts["event_station_links"] = len(rows)
    return {"links": len(rows)}


# ------------------------------------------------------------------ step 5: reconciliation
def reconcile(tracker: RunTracker) -> list[dict]:
    checks: list[dict] = []

    def record(name: str, expected: int | None, observed: int | None, sample: Any = None) -> None:
        disc = None if expected is None or observed is None else observed - expected
        checks.append({"check": name, "expected": expected, "observed": observed, "discrepancy": disc})
        with conn() as c, c.cursor() as cur:
            from psycopg.types.json import Jsonb
            cur.execute("""INSERT INTO integ.reconciliation (run_id, check_name, expected, observed, discrepancy, sample_missing)
                           VALUES (%s,%s,%s,%s,%s,%s)""", (tracker.run_id, name, expected, observed, disc, Jsonb(sample)))
            c.commit()

    try:
        from backend.database.mongodb.repository import flood_events_for_integration
        n_mongo = len(flood_events_for_integration(datasets_cfg()["noaa"]["flood_event_types"]))
        n_pg = query("SELECT count(*) n FROM integ.event_locations WHERE event_type = ANY(%s)",
                     (datasets_cfg()["noaa"]["flood_event_types"],))[0]["n"]
        record("mongodb.flood_events == postgres.event_locations", n_mongo, n_pg)
    except Exception as exc:
        record("mongodb.flood_events == postgres.event_locations", None, None, {"error": str(exc)})
    try:
        from backend.database.influxdb.repository import catalog
        sites = set(catalog()["sites"])
        pg_sites = {r["site_id"] for r in query("SELECT site_id FROM core.monitoring_stations")}
        record("influxdb.sites subset of postgres.stations", len(sites), len(sites & pg_sites),
               sorted(sites - pg_sites)[:50])
    except Exception as exc:
        record("influxdb.sites subset of postgres.stations", None, None, {"error": str(exc)})
    try:
        from backend.graph.queries import consistency_check
        for row in consistency_check():
            record(f"neo4j.{row['check']}", row["expected_from_postgres"], row["observed_in_neo4j"])
    except Exception as exc:
        record("neo4j.relationships", None, None, {"error": str(exc)})
    stale = query("""SELECT count(*) n FROM integ.canonical_entities WHERE last_seen < now() - interval '30 days'""")[0]["n"]
    record("stale canonical entities (not seen in 30 days)", 0, stale)
    tracker.counts["reconciliation_checks"] = len(checks)
    tracker.counts["reconciliation_discrepancies"] = sum(1 for c in checks if c["discrepancy"] not in (0, None))
    return checks


# ------------------------------------------------------------------ orchestrator
def run_integration(steps: list[str] | None = None) -> dict:
    from backend.geospatial.spatial_analysis import run_spatial_analysis
    from backend.graph.builder import sync_graph
    all_steps: list[tuple[str, Callable]] = [
        ("sync_events", sync_events),
        ("temporal_alignment", align_events_with_observations),
        ("spatial_derivation", lambda t: run_spatial_analysis()),
        ("graph_sync", lambda t: sync_graph()),
        ("reconciliation", reconcile),
    ]
    selected = [s for s in all_steps if steps is None or s[0] in steps]
    ic = _icfg()
    tracker = RunTracker("integration", "cross_model", {"steps": [s[0] for s in selected],
                                                       "spatial_tolerance_m": ic["spatial_tolerance_m"],
                                                       "temporal_pre_hours": ic["temporal_pre_hours"],
                                                       "temporal_post_hours": ic["temporal_post_hours"]})
    timings, results = {}, {}
    for name, fn in selected:
        t = time.perf_counter()
        try:
            results[name] = fn(tracker)
            timings[name] = round(time.perf_counter() - t, 3)
        except Exception as exc:
            timings[name] = round(time.perf_counter() - t, 3)
            log.exception("integration step %s failed", name)
            from backend.ingestion.tracking import _OPEN, _OPEN_LOCK
            with _OPEN_LOCK:
                nested = [t for t in _OPEN.values() if t.run_id != tracker.run_id and t._thread == tracker._thread]
            for t in nested:
                t.add("failed")
                t.finish("failed", f"{type(exc).__name__}: {exc}"[:1000])
            tracker.add("failed")
            tracker.reject(name, type(exc).__name__, str(exc)[:1000])
            results[name] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}",
                             "remediation": getattr(exc, "remediation", None)}
    tracker.counts.update({f"latency_s_{k}": v for k, v in timings.items()})
    summary = tracker.finish()
    return summary | {"step_results": results, "step_latency_s": timings}
