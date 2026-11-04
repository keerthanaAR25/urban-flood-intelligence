"""Content-based source classification and study-area coverage checks.

Folder names are only hints: a file is assigned to a source because its *content* matches
that source's schema (column names, raster naming conventions, OSM tags, ...)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from config.settings import datasets_cfg

SEN1_RE = re.compile(r"(?P<event>[A-Za-z][A-Za-z\-]*)_(?P<chip>\d+)_(?P<kind>S1Hand|LabelHand|S2Hand|S1OtsuLabelHand|JRCWaterHand|QC|S1|S2)\.tif{1,2}$",
                     re.IGNORECASE)

NOAA_COLS = {"EVENT_ID", "EPISODE_ID", "EVENT_TYPE", "STATE", "CZ_NAME", "BEGIN_YEARMONTH"}
TIGER_ROAD_FIELDS = {"LINEARID", "FULLNAME", "RTTYP", "MTFCC"}
TIGER_BOUNDARY_FIELDS = {"GEOID", "ALAND", "AWATER"}


def classify(rel_path: str, info: dict[str, Any]) -> str:
    name = Path(rel_path).name
    cols = set(info.get("columns") or [])
    upper = {c.upper() for c in cols}
    fields = set(info.get("fields") or [])
    if info.get("kind") == "raster":
        if SEN1_RE.search(name):
            return "sen1floods11"
        return "raster_other"
    if info.get("kind") == "vector":
        if TIGER_ROAD_FIELDS <= fields:
            return "tiger_roads"
        if TIGER_BOUNDARY_FIELDS <= fields and "TRACTCE" in fields:
            return "tiger_tracts"
        if TIGER_BOUNDARY_FIELDS <= fields and "BLKGRPCE" in fields:
            return "tiger_blockgroups"
        if TIGER_BOUNDARY_FIELDS <= fields and "COUNTYFP" in fields:
            return "tiger_boundaries"
        if any(k in name.lower() for k in ("flood", "inund", "fema", "nfhl")):
            return "flood_extent_vector"
        return "vector_other"
    if info.get("format") == "geojson":
        keys = {k.lower() for k in (info.get("property_keys") or {})}
        lname = name.lower()
        if "amenity" in keys or "emergency" in keys or "healthcare" in keys or "@id" in keys or "osm_id" in keys:
            return "osm_facilities"
        if any(k in lname for k in ("hospital", "shelter", "clinic", "fire")):
            return "osm_facilities"
        gtypes = set(info.get("geometry_types") or {})
        if any(k in lname for k in ("flood", "inund")) and gtypes & {"Polygon", "MultiPolygon"}:
            return "flood_extent_vector"
        return "geojson_other"
    if info.get("format") == "overpass_json":
        return "osm_facilities_raw"
    if info.get("format") == "usgs_rdb":
        return "usgs_timeseries"
    if info.get("kind") == "table":
        if NOAA_COLS <= upper:
            return "noaa_storm_events"
        if "GEO_ID" in upper and any(re.match(r"B01003_\d{3}[EM]", c) for c in upper):
            return "acs_b01003"
        if {"COLUMN NAME", "LABEL"} <= upper or {"COLUMN_NAME", "LABEL"} <= upper or (
                "acs" in name.lower() and "metadata" in name.lower()):
            return "acs_metadata"
        if {"MONITORING_LOCATION_ID", "PARAMETER_CODE"} <= upper and ({"TIME", "VALUE"} <= upper):
            return "usgs_timeseries"
        if {"MONITORING_LOCATION_ID", "PARAMETER_CODE"} <= upper or {"SITE_NO", "PARM_CD"} <= upper:
            return "usgs_metadata"
        if "SITE_NO" in upper and any(re.match(r"\d+_\d{5}", c) for c in upper):
            return "usgs_timeseries"
        return "table_other"
    if info.get("kind") == "text":
        if "B01003" in (info.get("head") or ""):
            return "acs_table_notes"
        return "text_other"
    if info.get("kind") == "json":
        keys = {str(k).lower() for k in (info.get("keys") or info.get("top_level_keys") or [])}
        if {"monitoring_location_id", "parameter_code"} & keys or "features" in keys:
            return "usgs_json"
        return "json_other"
    return "unrecognized"


TARGET_DB = {
    "noaa_storm_events": "mongodb", "usgs_timeseries": "influxdb", "usgs_json": "influxdb",
    "usgs_metadata": "postgres+influxdb", "tiger_roads": "postgres", "tiger_tracts": "postgres",
    "tiger_blockgroups": "postgres", "tiger_boundaries": "postgres", "acs_b01003": "postgres",
    "acs_metadata": "documentation", "acs_table_notes": "documentation",
    "osm_facilities": "postgres", "osm_facilities_raw": "postgres",
    "sen1floods11": "satellite pipeline -> postgres", "flood_extent_vector": "postgres",
}


def bbox_overlap(a: list[float] | None, b: list[float]) -> float | None:
    """Fraction of bbox a lying inside bbox b (None if a unknown)."""
    if not a or len(a) != 4:
        return None
    ix0, iy0, ix1, iy1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    area_a = max((a[2] - a[0]) * (a[3] - a[1]), 1e-12)
    return ((ix1 - ix0) * (iy1 - iy0)) / area_a


def coverage_status(source: str, info: dict[str, Any], rel_path: str) -> dict[str, Any]:
    sa = datasets_cfg()["study_area"]
    bbox = sa["bbox"]
    result: dict[str, Any] = {"method": None, "in_study_area": None, "detail": None}
    if info.get("bounds"):
        frac = bbox_overlap(info["bounds"], bbox)
        result.update(method="bounding_box", overlap_fraction=frac,
                      in_study_area=None if frac is None else frac > 0)
        if frac == 0:
            result["detail"] = f"bounds {info['bounds']} do not intersect study area bbox {bbox}"
        return result
    if source == "tiger_roads" and sa["geoid"] in Path(rel_path).name:
        result.update(method="filename_geoid", in_study_area=True)
    if source == "noaa_storm_events":
        result.update(method="attribute_filter_at_ingest", detail=f"filtered to STATE={sa['noaa_state']} and "
                      f"CZ_NAME in {sa['noaa_county_names']} during ingestion (scope configurable)")
    if source == "acs_b01003":
        prev = info.get("preview") or []
        geoids = [str(r.get("GEO_ID", "")) for r in prev]
        target = sa["geoid"]
        hit = any(g.endswith(target) or target in g[-11:-6] for g in geoids)
        result.update(method="geoid_prefix", in_study_area=hit if geoids else None,
                      sample_geoids=geoids[:5])
    return result
