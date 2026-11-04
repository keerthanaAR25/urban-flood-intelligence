"""USGS observations -> InfluxDB.

Schema: measurement=water_observation, tags={site_id, parameter_code, unit} (low cardinality),
fields={value (float), qualifiers (string), approval (string)}, timestamp=UTC ns.
Idempotency: InfluxDB identifies a point by (measurement, tag set, timestamp); rewriting the same
observation overwrites it instead of duplicating it."""
from __future__ import annotations

import time
from pathlib import Path

from influxdb_client import Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import database_cfg, datasets_cfg, get_settings
from backend.core.logging_setup import get_logger
from backend.database.influxdb.connection import client, initialize, measurement
from backend.discovery.inventory import files_for
from backend.ingestion.tracking import RunTracker
from backend.ingestion.usgs_parser import Observation, Rejected, parse_any, parse_metadata

log = get_logger(__name__)


def to_point(o: Observation) -> Point:
    p = Point(measurement()).tag("site_id", o.site_id).tag("parameter_code", o.parameter_code)
    if o.unit:
        p = p.tag("unit", o.unit)
    p = p.field("value", float(o.value))
    if o.qualifiers:
        p = p.field("qualifiers", str(o.qualifiers))
    if o.approval:
        p = p.field("approval", str(o.approval))
    return p.time(o.ts_utc, WritePrecision.S)


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, max=20), reraise=True)
def _write(write_api, points: list[Point]) -> None:
    s = get_settings()
    write_api.write(bucket=s.influx_bucket, org=s.influx_org, record=points)


def ingest_observations(paths: list[Path] | None = None, also_mirror_to_postgres: bool = True) -> dict:
    paths = paths if paths is not None else files_for("usgs_timeseries") + files_for("usgs_json")
    tracker = RunTracker("ingest", "usgs_timeseries", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("failed", "no USGS time-series file discovered")
    initialize()
    units = {k: v["unit"] for k, v in datasets_cfg()["usgs"]["parameters"].items()}
    batch_size = database_cfg()["influxdb"]["write_batch_size"]
    write_api = client().write_api(write_options=SYNCHRONOUS)
    max_points = 50_000 if get_settings().run_mode == "sample" else None
    sites: dict[str, set] = {}
    mirror: list[tuple] = []
    written = 0
    t0 = time.perf_counter()
    for path in paths:
        batch: list[Point] = []
        seen: set[tuple] = set()
        for item in parse_any(path, units):
            tracker.add("input")
            if isinstance(item, Rejected):
                tracker.reject(item.ref, "invalid_observation", item.reason)
                continue
            key = (item.site_id, item.parameter_code, item.ts_utc)
            if key in seen:
                tracker.add("duplicated")
                continue
            seen.add(key)
            tracker.add("accepted")
            sites.setdefault(item.site_id, set()).add(item.parameter_code)
            batch.append(to_point(item))
            if also_mirror_to_postgres:
                mirror.append((item.site_id, item.parameter_code, item.ts_utc, item.value))
            if len(batch) >= batch_size:
                written += _flush(write_api, batch, tracker)
                batch = []
            if max_points and tracker.counts["accepted"] >= max_points:
                break
        if batch:
            written += _flush(write_api, batch, tracker)
    elapsed = time.perf_counter() - t0
    tracker.counts["points_per_second"] = int(written / elapsed) if elapsed > 0 else 0
    # register stations (coordinates come only from metadata files, never invented)
    stations = _stations_from_metadata()
    for sid, parms in sites.items():
        st = stations.setdefault(sid, {"site_id": sid, "name": None, "lat": None, "lon": None,
                                       "parameters": [], "metadata": {}})
        st["parameters"] = sorted(set(st["parameters"]) | parms)
    try:
        from backend.ingestion.postgres_ingest import ingest_station_metadata
        ingest_station_metadata(list(stations.values()))
        if also_mirror_to_postgres and mirror:
            _mirror_pg(mirror)
    except Exception as exc:
        tracker.issue("postgres_station_registry_failed", str(exc))
    return tracker.finish()


def _flush(write_api, batch: list[Point], tracker: RunTracker) -> int:
    try:
        _write(write_api, batch)
        tracker.add("loaded", len(batch))
        return len(batch)
    except Exception as exc:
        tracker.add("failed", len(batch))
        tracker.reject(f"batch@{tracker.counts['input']}", "influx_write_error", str(exc)[:500])
        return 0


def _stations_from_metadata() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in files_for("usgs_metadata"):
        try:
            for st in parse_metadata(p):
                out[st["site_id"]] = st
        except Exception as exc:
            log.warning("cannot parse station metadata %s: %s", p, exc)
    return out


def _mirror_pg(rows: list[tuple]) -> None:
    """Copy into bench.water_observations - the single-database (PostgreSQL) alternative used ONLY for
    comparative benchmarking (PPT slide 20). Not used by analysis."""
    from backend.database.postgres.connection import conn
    with conn() as c, c.cursor() as cur:
        cur.execute("CREATE TEMP TABLE tmp_obs (LIKE bench.water_observations) ON COMMIT DROP")
        with cur.copy("COPY tmp_obs (site_id, parameter_code, ts, value) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        cur.execute("INSERT INTO bench.water_observations SELECT * FROM tmp_obs ON CONFLICT DO NOTHING")
        c.commit()
