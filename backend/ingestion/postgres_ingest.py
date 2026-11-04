"""Ingestion into PostgreSQL + PostGIS: TIGER roads, TIGER boundaries, ACS B01003, OSM facilities,
USGS station metadata and user-supplied flood extents.

All loads are idempotent: deterministic canonical ids + INSERT ... ON CONFLICT DO UPDATE."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb
from shapely import make_valid
from shapely.geometry import MultiLineString, MultiPolygon, Point
from shapely.geometry.base import BaseGeometry

from config.settings import datasets_cfg, get_settings
from backend.core.logging_setup import get_logger
from backend.database.postgres.connection import conn
from backend.discovery.inventory import files_for, load_inventory
from backend.ingestion.tracking import RunTracker
from backend.utils.ids import canonical_id, file_sha256

log = get_logger(__name__)
CENSUS_SPECIAL = {"-666666666", "-999999999", "-888888888", "-555555555", "-333333333", "-222222222",
                  "*****", "***", "(X)", "N", "null", "-", ""}


# ------------------------------------------------------------------ helpers
def register_source_file(cur, source: str, path: Path) -> int:
    root = get_settings().resolved_data_root()
    try:
        rel = str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        rel = str(path)
    cur.execute("""INSERT INTO integ.source_files (source, rel_path, sha256, size_bytes)
                   VALUES (%s,%s,%s,%s)
                   ON CONFLICT (source, rel_path) DO UPDATE SET sha256=EXCLUDED.sha256,
                     size_bytes=EXCLUDED.size_bytes, last_loaded_at=now()
                   RETURNING source_file_id""",
                (source, rel, file_sha256(path), path.stat().st_size))
    return cur.fetchone()["source_file_id"]


def clean_geometry(g: BaseGeometry | None, kind: str) -> tuple[BaseGeometry | None, str | None]:
    """Return a valid geometry of the requested family or (None, reason)."""
    if g is None:
        return None, "missing geometry"
    if g.is_empty:
        return None, "empty geometry"
    if not g.is_valid:
        g = make_valid(g)
    if kind == "line":
        parts = [p for p in getattr(g, "geoms", [g]) if p.geom_type in ("LineString", "MultiLineString")]
        lines = []
        for p in parts:
            lines.extend(getattr(p, "geoms", [p]))
        lines = [ln for ln in lines if not ln.is_empty and ln.length > 0]
        return (MultiLineString(lines), None) if lines else (None, "no line component after repair")
    if kind == "polygon":
        polys = []
        for p in getattr(g, "geoms", [g]):
            if p.geom_type == "Polygon":
                polys.append(p)
            elif p.geom_type == "MultiPolygon":
                polys.extend(p.geoms)
        polys = [p for p in polys if not p.is_empty and p.area > 0]
        return (MultiPolygon(polys), None) if polys else (None, "no polygon component after repair")
    return g, None


def _to_storage_crs(gdf: gpd.GeoDataFrame, tracker: RunTracker, path: Path) -> gpd.GeoDataFrame | None:
    epsg = datasets_cfg()["crs"]["storage_epsg"]
    if gdf.crs is None:
        tracker.issue("crs_missing", f"{path.name}: no CRS; refusing to guess")
        return None
    if gdf.crs.to_epsg() != epsg:
        tracker.add("transformed", len(gdf))
        gdf = gdf.to_crs(epsg)
    return gdf


def _sample_limit() -> int | None:
    return 5000 if get_settings().run_mode == "sample" else None


# ------------------------------------------------------------------ TIGER roads
def ingest_roads(paths: list[Path] | None = None) -> dict:
    paths = paths if paths is not None else files_for("tiger_roads")
    tracker = RunTracker("ingest", "tiger_roads", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("failed", "no TIGER road shapefile discovered")
    for path in paths:
        gdf = gpd.read_file(path, rows=_sample_limit())
        tracker.add("input", len(gdf))
        gdf = _to_storage_crs(gdf, tracker, path)
        if gdf is None:
            tracker.add("rejected", 0)
            continue
        metric = gdf.geometry.to_crs(datasets_cfg()["crs"]["analysis_epsg"]).length
        rows, seen = [], {}
        for idx, rec in gdf.iterrows():
            linearid = str(rec.get("LINEARID") or "").strip()
            if not linearid or linearid.lower() == "nan":
                tracker.reject(f"{path.name}#{idx}", "missing_id", "LINEARID missing")
                continue
            geom, why = clean_geometry(rec.geometry, "line")
            if geom is None:
                tracker.reject(f"{linearid}", "invalid_geometry", why)
                continue
            seg = seen.get(linearid, 0)
            seen[linearid] = seg + 1
            if seg:
                tracker.add("duplicated")  # same LINEARID on multiple features: kept as numbered segments
            cid = canonical_id("road", "tiger", f"{linearid}-{seg}")
            rows.append((cid, linearid, seg, _s(rec.get("FULLNAME")), _s(rec.get("RTTYP")), _s(rec.get("MTFCC")),
                         geom.wkb, float(metric.loc[idx])))
        with conn() as c, c.cursor() as cur:
            sfid = register_source_file(cur, "tiger_roads", path)
            cur.executemany("""
                INSERT INTO core.roads (canonical_id, linearid, segment_no, fullname, rttyp, mtfcc, geom, length_m, source_file_id)
                VALUES (%s,%s,%s,%s,%s,%s, ST_SetSRID(ST_GeomFromWKB(%s),4326), %s, """ + str(sfid) + """)
                ON CONFLICT (canonical_id) DO UPDATE SET fullname=EXCLUDED.fullname, rttyp=EXCLUDED.rttyp,
                    mtfcc=EXCLUDED.mtfcc, geom=EXCLUDED.geom, length_m=EXCLUDED.length_m, loaded_at=now()""", rows)
            _register_canonical(cur, "road", "tiger", [(r[0], f"{r[1]}-{r[2]}") for r in rows], "core.roads")
            c.commit()
        tracker.add("accepted", len(rows))
        tracker.add("loaded", len(rows))
    return tracker.finish()


def _s(v: Any) -> str | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    s = str(v).strip()
    return s or None


def _register_canonical(cur, entity_type: str, source_system: str, pairs: list[tuple[str, str]],
                        table: str | None = None) -> None:
    cur.executemany("""INSERT INTO integ.canonical_entities (canonical_id, entity_type, source_system, source_id, home_database)
                       VALUES (%s,%s,%s,%s,'postgres')
                       ON CONFLICT (canonical_id) DO UPDATE SET last_seen=now()""",
                    [(cid, entity_type, source_system, sid) for cid, sid in pairs])
    if table:
        cur.execute(f"""UPDATE integ.canonical_entities ce SET geom = ST_PointOnSurface(t.geom)
                        FROM {table} t WHERE t.canonical_id = ce.canonical_id AND ce.geom IS NULL""")


# ------------------------------------------------------------------ TIGER boundaries (tract / bg / county)
def ingest_boundaries(paths: list[Path] | None = None) -> dict:
    if paths is None:
        paths = files_for("tiger_tracts") + files_for("tiger_blockgroups") + files_for("tiger_boundaries")
    tracker = RunTracker("ingest", "tiger_boundaries", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("failed", "no TIGER tract/block-group/county boundary shapefile discovered; "
                                        "population areas cannot be given geometries")
    sa = datasets_cfg()["study_area"]
    for path in paths:
        gdf = gpd.read_file(path)
        tracker.add("input", len(gdf))
        gdf = _to_storage_crs(gdf, tracker, path)
        if gdf is None:
            continue
        btype = "tract" if "TRACTCE" in gdf.columns else "blockgroup" if "BLKGRPCE" in gdf.columns else "county"
        if "STATEFP" in gdf.columns and "COUNTYFP" in gdf.columns:
            before = len(gdf)
            gdf = gdf[(gdf["STATEFP"] == sa["state_fips"]) & (gdf["COUNTYFP"] == sa["county_fips"])]
            tracker.issue("filtered_outside_study_area", f"{before - len(gdf)} boundaries outside Harris County skipped",
                          before - len(gdf))
        rows = []
        for idx, rec in gdf.iterrows():
            geom, why = clean_geometry(rec.geometry, "polygon")
            if geom is None:
                tracker.reject(str(rec.get("GEOID")), "invalid_geometry", why)
                continue
            rows.append((str(rec["GEOID"]), btype, _s(rec.get("NAMELSAD") or rec.get("NAME")),
                         _f(rec.get("ALAND")), _f(rec.get("AWATER")), geom.wkb))
        with conn() as c, c.cursor() as cur:
            sfid = register_source_file(cur, "tiger_boundaries", path)
            cur.executemany("""INSERT INTO core.boundaries (geoid, boundary_type, name, aland_m2, awater_m2, geom, source_file_id)
                VALUES (%s,%s,%s,%s,%s, ST_Multi(ST_SetSRID(ST_GeomFromWKB(%s),4326)), """ + str(sfid) + """)
                ON CONFLICT (geoid) DO UPDATE SET name=EXCLUDED.name, geom=EXCLUDED.geom, loaded_at=now()""", rows)
            c.commit()
        tracker.add("accepted", len(rows))
        tracker.add("loaded", len(rows))
    return tracker.finish()


def _f(v: Any) -> float | None:
    try:
        x = float(v)
        return None if np.isnan(x) else x
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ ACS B01003
def parse_acs_b01003(path: Path) -> tuple[pd.DataFrame, list[dict]]:
    """Parse a data.census.gov B01003 export. Returns (rows, issues). Handles the label row and
    Census annotation/special codes. GEO_ID — never a row index — is the geographic key."""
    if path.suffix.lower() in (".xlsx", ".xls"):
        df = pd.read_excel(path, dtype=str)
    else:
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding_errors="replace")
    df.columns = [c.strip() for c in df.columns]
    issues: list[dict] = []
    if len(df) and df.iloc[0].get("GEO_ID", "").strip().lower() in {"geography", "id"}:
        df = df.iloc[1:].reset_index(drop=True)
    est_col = next((c for c in df.columns if re.fullmatch(r"B01003_001E", c, re.I)), None)
    moe_col = next((c for c in df.columns if re.fullmatch(r"B01003_001M", c, re.I)), None)
    if "GEO_ID" not in df.columns or est_col is None:
        raise ValueError(f"{path.name}: expected GEO_ID and B01003_001E columns, found {list(df.columns)[:10]}")
    out = []
    for _, r in df.iterrows():
        geo_id = r["GEO_ID"].strip()
        m = re.match(r"^(\d{3})\d{4}US(\d+)$", geo_id)
        if not m:
            issues.append({"geo_id": geo_id, "issue": "unparseable GEO_ID"})
            continue
        est_raw, moe_raw = r[est_col].strip(), (r[moe_col].strip() if moe_col else "")
        out.append({
            "geo_id": geo_id, "summary_level": m.group(1), "geoid": m.group(2), "name": r.get("NAME"),
            "total_population": _census_int(est_raw), "moe": _census_int(moe_raw),
            "estimate_annotation": est_raw if _census_int(est_raw) is None else None,
            "moe_annotation": moe_raw if moe_raw and _census_int(moe_raw) is None else None,
        })
    return pd.DataFrame(out), issues


def _census_int(v: str) -> int | None:
    v = (v or "").strip().replace(",", "")
    if v in CENSUS_SPECIAL or v.startswith("-") and v.strip("-").isdigit() and len(v) >= 9:
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def ingest_acs(paths: list[Path] | None = None) -> dict:
    paths = paths if paths is not None else files_for("acs_b01003")
    tracker = RunTracker("ingest", "acs_b01003", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("failed", "no ACS B01003 data file discovered")
    vintage_re = re.compile(r"ACSDT5Y(\d{4})", re.I)
    for path in paths:
        df, issues = parse_acs_b01003(path)
        tracker.add("input", len(df) + len(issues))
        for it in issues:
            tracker.reject(it["geo_id"], "bad_geo_id", it["issue"])
        suppressed = int(df["total_population"].isna().sum()) if len(df) else 0
        if suppressed:
            tracker.issue("suppressed_estimate", "estimate is a Census annotation/special code; stored as NULL",
                          suppressed)
        vm = vintage_re.search(path.name)
        with conn() as c, c.cursor() as cur:
            sfid = register_source_file(cur, "acs_b01003", path)
            cur.executemany("""INSERT INTO core.population_estimates (geo_id, geoid, summary_level, name, total_population,
                   moe, estimate_annotation, moe_annotation, acs_vintage, source_file_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (geo_id) DO UPDATE SET total_population=EXCLUDED.total_population, moe=EXCLUDED.moe,
                     estimate_annotation=EXCLUDED.estimate_annotation, name=EXCLUDED.name, loaded_at=now()""",
                            [(r.geo_id, r.geoid, r.summary_level, r.name, _nullable_int(r.total_population),
                              _nullable_int(r.moe), r.estimate_annotation, r.moe_annotation,
                              f"ACS 5-year {vm.group(1)}" if vm else None, sfid) for r in df.itertuples()])
            c.commit()
        tracker.add("accepted", len(df))
        tracker.add("loaded", len(df))
        levels = sorted(set(df["summary_level"])) if len(df) else []
        if levels == ["050"]:
            tracker.issue("coarse_geography", "county-level totals only: sub-county population exposure "
                                              "cannot be estimated with this file")
    return tracker.finish()


def _nullable_int(v: Any) -> int | None:
    if v is None or (isinstance(v, float) and np.isnan(v)) or pd.isna(v):
        return None
    return int(v)


# ------------------------------------------------------------------ OSM facilities
# OSM amenity=shelter is mostly NOT emergency sheltering (bus stops, picnic pavilions, weather shelters).
# Only explicit emergency/social-facility tags count as 'shelter'; amenity=shelter with a non-emergency
# shelter_type is excluded; amenity=shelter without shelter_type is kept as 'shelter_unverified'.
NON_EMERGENCY_SHELTER_TYPES = {"public_transport", "picnic_shelter", "basic_hut", "lean_to", "weather_shelter",
                               "rock_shelter", "changing_rooms", "field_shelter", "sun_shelter", "gazebo", "pergola",
                               "bicycle_parking", "smoking_area", "wildlife_hide", "parking"}


def _tags(props: dict) -> dict[str, str]:
    return {str(k).lower(): str(v).strip().lower() for k, v in props.items() if v not in (None, "")}


def non_emergency_reason(props: dict) -> str | None:
    """Reason a feature is a non-emergency shelter (excluded), or None."""
    t = _tags(props)
    if t.get("amenity") == "shelter" and t.get("shelter_type") in NON_EMERGENCY_SHELTER_TYPES \
            and t.get("emergency") not in ("shelter", "assembly_point") and t.get("social_facility") != "shelter":
        return f"shelter_type={t['shelter_type']}"
    if t.get("highway") == "bus_stop" or t.get("public_transport") in ("platform", "stop_position"):
        return "public transport stop"
    return None


def facility_type_of(props: dict, file_hint: str) -> str | None:
    t = _tags(props)
    if t.get("amenity") == "hospital" or t.get("healthcare") == "hospital":
        return "hospital"
    if t.get("amenity") == "clinic" or t.get("healthcare") == "clinic":
        return "clinic"
    if t.get("amenity") == "fire_station":
        return "fire_station"
    if t.get("emergency") in ("shelter", "assembly_point") or t.get("social_facility") == "shelter":
        return "shelter"
    if t.get("amenity") == "shelter":
        return "shelter_unverified"
    hint = file_hint.lower()
    if "hospital" in hint:
        return "hospital"
    if "shelter" in hint:
        return "shelter_unverified"
    for word in ("clinic", "fire_station"):
        if word in hint:
            return word
    return None


def osm_source_id(props: dict, feature_id: Any) -> str | None:
    for k in ("@id", "id", "osm_id", "@osmId"):
        v = props.get(k)
        if v not in (None, ""):
            v = str(v)
            if "/" in v:
                return v
            otype = props.get("@type") or props.get("osm_type") or props.get("type")
            return f"{otype}/{v}" if otype in ("node", "way", "relation") else v
    if feature_id not in (None, ""):
        return str(feature_id)
    return None


def ingest_facilities(paths: list[Path] | None = None) -> dict:
    paths = paths if paths is not None else files_for("osm_facilities")
    tracker = RunTracker("ingest", "osm_facilities", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("failed", "no facility GeoJSON discovered")
    for path in paths:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        feats = doc.get("features", [])
        tracker.add("input", len(feats))
        rows, seen = [], set()
        for i, f in enumerate(feats):
            props = f.get("properties") or {}
            sid = osm_source_id(props, f.get("id"))
            if not sid:
                tracker.reject(f"{path.name}#{i}", "missing_id", "feature has no OSM identifier")
                continue
            if sid in seen:
                tracker.add("duplicated")
                continue
            seen.add(sid)
            why = non_emergency_reason(props)
            if why:
                tracker.add("excluded_non_emergency_shelter")
                tracker.issue("excluded_non_emergency_shelter", f"not an emergency facility ({why})")
                continue
            ftype = facility_type_of(props, path.stem)
            if ftype is None:
                tracker.reject(sid, "unknown_type", "no recognizable facility tag")
                continue
            try:
                from shapely.geometry import shape
                g = shape(f["geometry"]) if f.get("geometry") else None
            except Exception as exc:
                tracker.reject(sid, "invalid_geometry", str(exc))
                continue
            g, why = clean_geometry(g, "any")
            if g is None:
                tracker.reject(sid, "invalid_geometry", why)
                continue
            point = g if g.geom_type == "Point" else g.representative_point()
            footprint = None if g.geom_type == "Point" else g
            if g.geom_type != "Point":
                tracker.add("transformed")
            cap = _capacity(props)
            rows.append((canonical_id("facility", "osm", sid), sid, ftype, props.get("name"), cap,
                         Jsonb(props), point.wkb, footprint.wkb if footprint is not None else None))
        with conn() as c, c.cursor() as cur:
            sfid = register_source_file(cur, "osm_facilities", path)
            cur.executemany("""INSERT INTO core.facilities (canonical_id, source_system, source_id, facility_type, name,
                    capacity, properties, geom, footprint, source_file_id)
                VALUES (%s,'osm',%s,%s,%s,%s,%s, ST_SetSRID(ST_GeomFromWKB(%s),4326),
                        ST_SetSRID(ST_GeomFromWKB(%s),4326), """ + str(sfid) + """)
                ON CONFLICT (canonical_id) DO UPDATE SET name=EXCLUDED.name, facility_type=EXCLUDED.facility_type,
                    capacity=EXCLUDED.capacity, properties=EXCLUDED.properties, geom=EXCLUDED.geom,
                    footprint=EXCLUDED.footprint, loaded_at=now()""", rows)
            _register_canonical(cur, "facility", "osm", [(r[0], r[1]) for r in rows], "core.facilities")
            keep = [r[0] for r in rows]
            cur.execute("""UPDATE core.facilities SET duplicate_of = NULL WHERE duplicate_of IN (
                             SELECT canonical_id FROM core.facilities WHERE source_file_id = %s AND NOT (canonical_id = ANY(%s)))""",
                        (sfid, keep))
            cur.execute("""DELETE FROM core.facilities WHERE source_file_id = %s AND NOT (canonical_id = ANY(%s))
                           RETURNING canonical_id""", (sfid, keep))
            stale = [x["canonical_id"] for x in cur.fetchall()]
            if stale:
                cur.execute("DELETE FROM integ.canonical_entities WHERE canonical_id = ANY(%s)", (stale,))
                tracker.counts["stale_removed"] = tracker.counts.get("stale_removed", 0) + len(stale)
            c.commit()
        tracker.add("accepted", len(rows))
        tracker.add("loaded", len(rows))
    tracker.counts["cross_file_duplicates_flagged"] = flag_spatial_duplicates()
    return tracker.finish()


def _capacity(props: dict) -> int | None:
    for k in ("beds", "capacity"):
        v = props.get(k)
        try:
            return int(str(v).strip()) if v not in (None, "") else None
        except ValueError:
            continue
    return None


def flag_spatial_duplicates(distance_m: float = 50.0) -> int:
    """Flag (not delete) likely duplicates: same type, same normalized name, within distance_m.
    Unnamed facilities are never merged — proximity alone is not evidence of identity."""
    with conn() as c, c.cursor() as cur:
        cur.execute("UPDATE core.facilities SET duplicate_of = NULL")
        cur.execute("""
            WITH pairs AS (
              SELECT b.canonical_id AS dup, min(a.canonical_id) AS keep
              FROM core.facilities a JOIN core.facilities b
                ON a.facility_type = b.facility_type AND a.canonical_id < b.canonical_id
               AND a.name IS NOT NULL AND lower(trim(a.name)) = lower(trim(b.name))
               AND ST_DWithin(a.geom::geography, b.geom::geography, %s)
              GROUP BY b.canonical_id)
            UPDATE core.facilities f SET duplicate_of = p.keep FROM pairs p WHERE f.canonical_id = p.dup""",
                    (distance_m,))
        n = cur.rowcount
        c.commit()
    return n


# ------------------------------------------------------------------ USGS station metadata (coordinates if present)
def ingest_station_metadata(stations: list[dict]) -> dict:
    """stations: dicts with site_id, name, lat, lon (may be None), parameters, metadata."""
    tracker = RunTracker("ingest", "usgs_stations", {"n": len(stations)})
    tracker.add("input", len(stations))
    rows = []
    for s in stations:
        sid = str(s.get("site_id") or "").strip()
        if not sid:
            tracker.reject("?", "missing_id", "station without site id")
            continue
        lat, lon = _f(s.get("lat")), _f(s.get("lon"))
        wkb = Point(lon, lat).wkb if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 else None
        if wkb is None:
            tracker.issue("no_coordinates", "station has no coordinates; not placed on map/spatial matching")
        rows.append((sid, canonical_id("station", "usgs", sid), s.get("name"), wkb,
                     sorted(set(s.get("parameters") or [])), Jsonb(s.get("metadata") or {})))
    with conn() as c, c.cursor() as cur:
        cur.executemany("""INSERT INTO core.monitoring_stations (site_id, canonical_id, name, geom, parameters, metadata)
            VALUES (%s,%s,%s, ST_SetSRID(ST_GeomFromWKB(%s),4326), %s, %s)
            ON CONFLICT (site_id) DO UPDATE SET name=COALESCE(EXCLUDED.name, core.monitoring_stations.name),
              geom=COALESCE(EXCLUDED.geom, core.monitoring_stations.geom),
              parameters=(SELECT ARRAY(SELECT DISTINCT unnest(core.monitoring_stations.parameters || EXCLUDED.parameters))),
              metadata=core.monitoring_stations.metadata || EXCLUDED.metadata, loaded_at=now()""", rows)
        cur.executemany("""INSERT INTO integ.canonical_entities (canonical_id, entity_type, source_system, source_id, home_database)
            VALUES (%s,'station','usgs',%s,'influxdb') ON CONFLICT (canonical_id) DO UPDATE SET last_seen=now()""",
                        [(r[1], r[0]) for r in rows])
        c.commit()
    tracker.add("accepted", len(rows))
    tracker.add("loaded", len(rows))
    return tracker.finish()


# ------------------------------------------------------------------ flood extents
def upsert_flood_extents(records: list[dict], tracker: RunTracker) -> int:
    """records: canonical_id, extent_type, source_ref, confidence, derivation, geom (shapely, EPSG:4326),
    optional event_canonical_id, valid_from, valid_to."""
    bbox = datasets_cfg()["study_area"]["bbox"]
    min_area = datasets_cfg()["flood_evidence"]["min_polygon_area_m2"]
    rows = []
    for r in records:
        geom, why = clean_geometry(r["geom"], "polygon")
        if geom is None:
            tracker.reject(r["canonical_id"], "invalid_geometry", why)
            continue
        rows.append((r["canonical_id"], r["extent_type"], r.get("event_canonical_id"), r["source_ref"],
                     float(r["confidence"]), r["derivation"], r.get("valid_from"), r.get("valid_to"), geom.wkb))
    if not rows:
        return 0
    with conn() as c, c.cursor() as cur:
        cur.executemany("""INSERT INTO core.flood_extents (canonical_id, extent_type, event_canonical_id, source_ref,
                confidence, derivation, valid_from, valid_to, geom)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s, ST_Multi(ST_SetSRID(ST_GeomFromWKB(%s),4326)))
            ON CONFLICT (canonical_id) DO UPDATE SET geom=EXCLUDED.geom, confidence=EXCLUDED.confidence,
              derivation=EXCLUDED.derivation, valid_from=EXCLUDED.valid_from, valid_to=EXCLUDED.valid_to""", rows)
        cur.execute("""UPDATE core.flood_extents SET
              area_m2 = ST_Area(geom::geography),
              in_study_area = ST_Intersects(geom, ST_MakeEnvelope(%s,%s,%s,%s,4326))""", tuple(bbox))
        # if a county boundary is loaded, use it for exact containment
        cur.execute("""UPDATE core.flood_extents f SET in_study_area = ST_Intersects(f.geom, b.geom)
                       FROM core.boundaries b WHERE b.boundary_type='county' AND b.geoid=%s""",
                    (datasets_cfg()["study_area"]["geoid"],))
        cur.execute("DELETE FROM core.flood_extents WHERE extent_type='sar_derived' AND area_m2 < %s", (min_area,))
        removed = cur.rowcount
        _register_canonical(cur, "flood_area", "derived", [(r[0], r[3]) for r in rows], "core.flood_extents")
        cur.execute("DELETE FROM integ.canonical_entities ce WHERE entity_type='flood_area' AND NOT EXISTS "
                    "(SELECT 1 FROM core.flood_extents f WHERE f.canonical_id=ce.canonical_id)")
        c.commit()
    if removed:
        tracker.issue("speckle_removed", f"SAR polygons smaller than {min_area} m2 removed", removed)
    return len(rows) - removed


def ingest_user_flood_extents(paths: list[Path] | None = None) -> dict:
    paths = paths if paths is not None else files_for("flood_extent_vector")
    tracker = RunTracker("ingest", "user_flood_extents", {"files": [p.name for p in paths]})
    if not paths:
        return tracker.finish("succeeded", "no user-supplied flood extent files (optional source)")
    conf = datasets_cfg()["flood_evidence"]["user_supplied_confidence"]
    for path in paths:
        gdf = gpd.read_file(path)
        tracker.add("input", len(gdf))
        gdf = _to_storage_crs(gdf, tracker, path)
        if gdf is None:
            continue
        recs = [{"canonical_id": canonical_id("flood_area", "user", f"{path.stem}-{i}"), "extent_type": "user_supplied",
                 "source_ref": f"{path.name}#{i}", "confidence": conf,
                 "derivation": f"user-supplied polygon file {path.name}", "geom": g}
                for i, g in enumerate(gdf.geometry)]
        n = upsert_flood_extents(recs, tracker)
        tracker.add("accepted", n)
        tracker.add("loaded", n)
    return tracker.finish()


def ingest_all_postgres() -> dict[str, Any]:
    inv = load_inventory()
    if inv is None:
        from backend.discovery.inventory import discover
        inv = discover()
    results = {}
    for name, fn in [("roads", ingest_roads), ("boundaries", ingest_boundaries), ("acs", ingest_acs),
                     ("facilities", ingest_facilities), ("user_flood_extents", ingest_user_flood_extents)]:
        try:
            results[name] = fn()
        except Exception as exc:
            log.exception("postgres ingestion %s failed", name)
            from backend.ingestion.tracking import fail_open_trackers
            fail_open_trackers(f"{type(exc).__name__}: {exc}")
            results[name] = {"status": "failed", "message": f"{type(exc).__name__}: {exc}"}
    return results
