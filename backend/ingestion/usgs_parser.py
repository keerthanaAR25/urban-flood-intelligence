"""USGS water observation parsing. Supports:
  * NWIS RDB (tab-delimited, '#' header, columns like '<ts_id>_<parm>' + '<ts_id>_<parm>_cd')
  * OGC Water Data API CSV (monitoring_location_id, parameter_code, time, value, unit_of_measure, ...)
  * OGC Water Data API GeoJSON/JSON (features[].properties with the same fields)
  * NWIS IV WaterML-JSON (value.timeSeries[])
Every observation becomes: site_id, parameter_code, ts_utc, value (float), unit, qualifiers, approval.
Missing / non-numeric values stay missing (rejected with reason), never imputed.
Gage height (00065) is a water-surface height above a local gauge datum - it is NOT flood depth."""
from __future__ import annotations

import gzip
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from backend.utils.timeutils import localize_to_utc, to_utc

_RDB_COL = re.compile(r"^(\d+)_(\d{5})$")


@dataclass
class Observation:
    site_id: str
    parameter_code: str
    ts_utc: Any
    value: float
    unit: str | None = None
    qualifiers: str | None = None
    approval: str | None = None
    source_ref: str | None = None


@dataclass
class Rejected:
    ref: str
    reason: str
    raw: Any = None


def normalize_site(site: Any) -> str | None:
    if site is None:
        return None
    s = str(site).strip()
    if s.upper().startswith("USGS-"):
        s = s[5:]
    return s or None


def _open(path: Path):
    if path.suffix.lower() == ".gz":
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", errors="replace")
    return open(path, "r", encoding="utf-8-sig", errors="replace")


def _float(v: Any) -> float | None:
    try:
        x = float(str(v).strip())
        return None if pd.isna(x) else x
    except (TypeError, ValueError):
        return None


def parse_rdb(path: Path, units: dict[str, str]) -> Iterator[Observation | Rejected]:
    with _open(path) as fh:
        lines = [ln.rstrip("\n") for ln in fh if not ln.startswith("#")]
    if len(lines) < 2:
        return
    header = lines[0].split("\t")
    for ln_no, line in enumerate(lines[2:], start=3):
        cells = dict(zip(header, line.split("\t")))
        site = normalize_site(cells.get("site_no"))
        tz = cells.get("tz_cd")
        ts = localize_to_utc(cells.get("datetime"), tz)
        if not site or ts is None:
            yield Rejected(f"{path.name}:{ln_no}", "missing site or unparseable timestamp/timezone", cells)
            continue
        for col, raw in cells.items():
            m = _RDB_COL.match(col)
            if not m:
                continue
            parm = m.group(2)
            val = _float(raw)
            if val is None:
                if raw not in ("", None):
                    # e.g. 'Ice', 'Eqp', 'Bkw' status codes: an explicit non-measurement
                    yield Rejected(f"{path.name}:{ln_no}:{parm}", f"non-numeric value '{raw}'", None)
                else:
                    yield Rejected(f"{path.name}:{ln_no}:{parm}", "missing value", None)
                continue
            yield Observation(site, parm, ts, val, units.get(parm), cells.get(f"{col}_cd"), None,
                              f"{path.name}:{ln_no}")


def _records_from_ogc(records: list[dict], ref: str, units: dict[str, str]) -> Iterator[Observation | Rejected]:
    for i, r in enumerate(records):
        site = normalize_site(r.get("monitoring_location_id") or r.get("site_no"))
        parm = str(r.get("parameter_code") or "").strip().zfill(5) if r.get("parameter_code") else None
        ts = to_utc(r.get("time") or r.get("datetime"))
        val = _float(r.get("value"))
        if not site or not parm or ts is None:
            yield Rejected(f"{ref}:{i}", "missing site/parameter or timestamp without offset", r)
            continue
        if val is None:
            yield Rejected(f"{ref}:{i}", "missing or non-numeric value", None)
            continue
        q = r.get("qualifier")
        yield Observation(site, parm, ts, val, r.get("unit_of_measure") or units.get(parm),
                          json.dumps(q) if isinstance(q, (list, dict)) else q, r.get("approval_status"), f"{ref}:{i}")


def parse_ogc_csv(path: Path, units: dict[str, str]) -> Iterator[Observation | Rejected]:
    for chunk in pd.read_csv(path, dtype=str, chunksize=100_000, keep_default_na=False, compression="infer"):
        chunk.columns = [c.strip().lower() for c in chunk.columns]
        yield from _records_from_ogc(chunk.to_dict(orient="records"), path.name, units)


def parse_json(path: Path, units: dict[str, str]) -> Iterator[Observation | Rejected]:
    with _open(path) as fh:
        doc = json.load(fh)
    if isinstance(doc, dict) and "value" in doc and isinstance(doc["value"], dict) and "timeSeries" in doc["value"]:
        for ts_obj in doc["value"]["timeSeries"]:
            site = normalize_site(ts_obj["sourceInfo"]["siteCode"][0]["value"])
            var = ts_obj["variable"]
            parm = var["variableCode"][0]["value"]
            unit = var.get("unit", {}).get("unitCode") or units.get(parm)
            nodata = var.get("noDataValue")
            for block in ts_obj.get("values", []):
                for i, v in enumerate(block.get("value", [])):
                    val = _float(v.get("value"))
                    ts = to_utc(v.get("dateTime"))
                    ref = f"{path.name}:{site}:{parm}:{i}"
                    if val is None or (nodata is not None and val == float(nodata)) or ts is None:
                        yield Rejected(ref, "missing/no-data value or bad timestamp", None)
                        continue
                    yield Observation(site, parm, ts, val, unit, ",".join(v.get("qualifiers", [])), None, ref)
        return
    if isinstance(doc, dict) and "features" in doc:
        yield from _records_from_ogc([f.get("properties") or {} for f in doc["features"]], path.name, units)
        return
    if isinstance(doc, list):
        yield from _records_from_ogc(doc, path.name, units)


def parse_any(path: Path, units: dict[str, str]) -> Iterator[Observation | Rejected]:
    name = path.name.lower()
    with _open(path) as fh:
        head = fh.read(4096)
    if name.endswith((".json", ".geojson", ".json.gz")) or head.lstrip().startswith(("{", "[")):
        yield from parse_json(path, units)
    elif head.startswith("#") or "agency_cd\tsite_no" in head:
        yield from parse_rdb(path, units)
    else:
        yield from parse_ogc_csv(path, units)


def parse_metadata(path: Path) -> list[dict]:
    """Time-series metadata -> station dicts (site_id, name, lat, lon, parameters, metadata).
    Coordinates are taken only from explicit fields/geometry; never inferred."""
    stations: dict[str, dict] = {}
    recs: list[dict] = []
    name = path.name.lower()
    if name.endswith((".json", ".geojson")):
        with _open(path) as fh:
            doc = json.load(fh)
        for f in doc.get("features", doc if isinstance(doc, list) else []):
            props = dict(f.get("properties") or f)
            g = f.get("geometry") if isinstance(f, dict) else None
            if g and g.get("type") == "Point":
                props["_lon"], props["_lat"] = g["coordinates"][:2]
            recs.append(props)
    else:
        with _open(path) as fh:
            head = fh.read(2048)
        if head.startswith("#"):
            with _open(path) as fh:
                lines = [ln.rstrip("\n") for ln in fh if not ln.startswith("#")]
            hdr = lines[0].split("\t")
            recs = [dict(zip(hdr, ln.split("\t"))) for ln in lines[2:]]
        else:
            recs = pd.read_csv(path, dtype=str, keep_default_na=False).to_dict(orient="records")
    for r in recs:
        lr = {str(k).lower(): v for k, v in r.items()}
        site = normalize_site(lr.get("monitoring_location_id") or lr.get("site_no"))
        if not site:
            continue
        st = stations.setdefault(site, {"site_id": site, "name": None, "lat": None, "lon": None,
                                        "parameters": [], "metadata": {"timeseries": []}})
        st["name"] = st["name"] or lr.get("station_nm") or lr.get("monitoring_location_name")
        lat = _float(lr.get("dec_lat_va") or lr.get("latitude") or lr.get("_lat"))
        lon = _float(lr.get("dec_long_va") or lr.get("longitude") or lr.get("_lon"))
        if lat is not None and lon is not None:
            st["lat"], st["lon"] = lat, lon
        parm = lr.get("parameter_code") or lr.get("parm_cd")
        if parm:
            st["parameters"].append(str(parm).zfill(5))
            st["metadata"]["timeseries"].append({k: lr.get(k) for k in (
                "id", "parameter_code", "parameter_name", "unit_of_measure", "begin", "end", "statistic_id",
                "computation_identifier", "last_modified") if lr.get(k)})
    return list(stations.values())
