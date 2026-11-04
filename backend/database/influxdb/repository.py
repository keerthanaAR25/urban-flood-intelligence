"""Flux queries for the time-series module. All parameters are validated before interpolation into Flux."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from config.settings import get_settings
from backend.core.errors import InvalidRequest
from backend.database.influxdb.connection import client, measurement

_SAFE_ID = re.compile(r"^[A-Za-z0-9\-_.]{1,32}$")
_WINDOW = re.compile(r"^\d{1,4}(m|h|d|w|mo)$")
AGG_FNS = {"mean", "max", "min", "median", "sum", "count", "last"}


def _check_id(v: str, what: str) -> str:
    if not _SAFE_ID.match(v):
        raise InvalidRequest(f"invalid {what}: {v!r}")
    return v


def _rng(start: datetime | None, stop: datetime | None) -> str:
    s = (start or datetime(1900, 1, 1, tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    e = (stop or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"range(start: {s}, stop: {e})"


def _filters(site_ids: list[str] | None, parameter_code: str | None) -> str:
    out = [f'|> filter(fn: (r) => r._measurement == "{measurement()}" and r._field == "value")']
    if site_ids:
        cond = " or ".join(f'r.site_id == "{_check_id(s, "site_id")}"' for s in site_ids)
        out.append(f"|> filter(fn: (r) => {cond})")
    if parameter_code:
        out.append(f'|> filter(fn: (r) => r.parameter_code == "{_check_id(parameter_code, "parameter_code")}")')
    return "\n  ".join(out)


def _run(flux: str) -> tuple[list[dict], float]:
    t = time.perf_counter()
    tables = client().query_api().query(flux, org=get_settings().influx_org)
    rows = [{"time": rec.values.get("_time"), "site_id": rec.values.get("site_id"),
             "parameter_code": rec.values.get("parameter_code"), "unit": rec.values.get("unit"),
             "value": rec.get_value()} for table in tables for rec in table.records]
    return rows, round((time.perf_counter() - t) * 1000, 2)


def series(site_ids: list[str] | None, parameter_code: str | None, start: datetime | None, stop: datetime | None,
           window: str | None = None, fn: str = "mean", limit: int = 20000) -> dict:
    if window and not _WINDOW.match(window):
        raise InvalidRequest(f"invalid window {window!r}; use e.g. 15m, 1h, 1d")
    if fn not in AGG_FNS:
        raise InvalidRequest(f"aggregate fn must be one of {sorted(AGG_FNS)}")
    flux = f'from(bucket: "{get_settings().influx_bucket}")\n  |> {_rng(start, stop)}\n  {_filters(site_ids, parameter_code)}'
    if window:
        flux += f"\n  |> aggregateWindow(every: {window}, fn: {fn}, createEmpty: false)"
    flux += f"\n  |> limit(n: {int(min(limit, 200000))})"
    rows, ms = _run(flux)
    return {"rows": rows, "count": len(rows), "elapsed_ms": ms, "flux": flux}


def summary(site_ids: list[str] | None, parameter_code: str | None, start: datetime | None,
            stop: datetime | None) -> dict:
    base = f'from(bucket: "{get_settings().influx_bucket}")\n  |> {_rng(start, stop)}\n  {_filters(site_ids, parameter_code)}'
    out = {}
    t = time.perf_counter()
    for name, tail in [("count", "|> count()"), ("mean", "|> mean()"), ("min", "|> min()"), ("max", "|> max()"),
                       ("p50", '|> quantile(q: 0.5, method: "exact_mean")'),
                       ("p95", '|> quantile(q: 0.95, method: "exact_mean")'),
                       ("first", "|> first()"), ("last", "|> last()")]:
        rows, _ = _run(base + "\n  |> group(columns: [\"site_id\", \"parameter_code\", \"unit\"])\n  " + tail)
        for r in rows:
            key = f"{r['site_id']}|{r['parameter_code']}"
            d = out.setdefault(key, {"site_id": r["site_id"], "parameter_code": r["parameter_code"], "unit": r["unit"]})
            d[name] = r["value"]
            if name in ("first", "last"):
                d[f"{name}_time"] = r["time"]
    return {"stats": list(out.values()), "elapsed_ms": round((time.perf_counter() - t) * 1000, 2)}


def catalog() -> dict:
    """Distinct sites and parameters present (driven by actual data, not configuration)."""
    b = get_settings().influx_bucket
    flux = f'''import "influxdata/influxdb/schema"
schema.tagValues(bucket: "{b}", tag: "site_id", start: 1900-01-01T00:00:00Z)'''
    t = time.perf_counter()
    sites = [r.get_value() for tbl in client().query_api().query(flux) for r in tbl.records]
    flux_p = f'''import "influxdata/influxdb/schema"
schema.tagValues(bucket: "{b}", tag: "parameter_code", start: 1900-01-01T00:00:00Z)'''
    parms = [r.get_value() for tbl in client().query_api().query(flux_p) for r in tbl.records]
    return {"sites": sorted(sites), "parameters": sorted(parms), "elapsed_ms": round((time.perf_counter() - t) * 1000, 2)}


def gaps(site_id: str, parameter_code: str, start: datetime | None, stop: datetime | None,
         expected_interval_min: int = 15, tolerance: float = 2.0) -> dict:
    """Missing-interval detection: gaps longer than tolerance x expected interval."""
    res = series([site_id], parameter_code, start, stop, None, limit=200000)
    times = sorted(r["time"] for r in res["rows"])
    thr = expected_interval_min * 60 * tolerance
    found = [{"gap_start": a, "gap_end": b, "minutes": round((b - a).total_seconds() / 60, 1)}
             for a, b in zip(times, times[1:]) if (b - a).total_seconds() > thr]
    return {"site_id": site_id, "parameter_code": parameter_code, "n_points": len(times),
            "expected_interval_min": expected_interval_min, "gaps": found[:1000], "gap_count": len(found)}


def peak_in_window(site_id: str, parameter_code: str, start: datetime, stop: datetime) -> dict | None:
    flux = (f'from(bucket: "{get_settings().influx_bucket}")\n  |> {_rng(start, stop)}\n  '
            f'{_filters([site_id], parameter_code)}\n  |> max()')
    rows, _ = _run(flux)
    if not rows:
        return None
    cnt_rows, _ = _run(f'from(bucket: "{get_settings().influx_bucket}")\n  |> {_rng(start, stop)}\n  '
                       f'{_filters([site_id], parameter_code)}\n  |> count()')
    return {"peak": rows[0]["value"], "time": rows[0]["time"], "n": cnt_rows[0]["value"] if cnt_rows else 0}


def percentile_of(site_id: str, parameter_code: str, value: float) -> float | None:
    """Empirical percentile of value within the station's full loaded record."""
    b = get_settings().influx_bucket
    base = f'from(bucket: "{b}")\n  |> range(start: 1900-01-01T00:00:00Z)\n  {_filters([site_id], parameter_code)}'
    below, _ = _run(base + f"\n  |> filter(fn: (r) => r._value <= {float(value)})\n  |> count()")
    total, _ = _run(base + "\n  |> count()")
    if not total or not total[0]["value"]:
        return None
    return (below[0]["value"] if below else 0) / total[0]["value"]


def bucket_cardinality() -> dict:
    flux = f'''import "influxdata/influxdb"
influxdb.cardinality(bucket: "{get_settings().influx_bucket}", start: 1900-01-01T00:00:00Z)'''
    rows = [r.get_value() for tbl in client().query_api().query(flux) for r in tbl.records]
    return {"series_cardinality": rows[0] if rows else None}
