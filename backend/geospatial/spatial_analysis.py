"""Spatial derivations in PostGIS. Every derived row records its derivation rule and confidence.

Semantics (enforced, documented in docs/methodology.md):
  * road_exposure      = GEOMETRIC intersection with flood evidence. It is NOT passability.
  * facility_exposure  = facility within / within buffer distance of flood evidence.
  * population_exposure= area-weighted ESTIMATE (uniform density assumption) - only with real boundaries.
  * facility_access_roads = roads within a radius of the facility (candidate access, not verified driveway).
"""
from __future__ import annotations

from config.settings import datasets_cfg, scoring_cfg
from backend.core.logging_setup import get_logger
from backend.database.postgres.connection import conn
from backend.ingestion.tracking import RunTracker

log = get_logger(__name__)


def _deg(metres: float) -> float:
    """Conservative metres->degrees for an index prefilter: 1 degree >= ~96 km at Harris County latitudes,
    so dividing by 80 km over-covers the search radius (the exact ST_DWithin test follows)."""
    return float(metres) / 80_000.0


def _epsg() -> int:
    return int(datasets_cfg()["crs"]["analysis_epsg"])


def compute_road_exposure(tracker: RunTracker) -> int:
    e = _epsg()
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM analytics.road_exposure")
        cur.execute(f"""
            INSERT INTO analytics.road_exposure (road_canonical_id, flood_canonical_id, intersect_length_m,
                road_length_m, intersect_pct, exposure_class, confidence, derivation)
            SELECT r.canonical_id, f.canonical_id,
                   ST_Length(ST_Transform(ST_Intersection(r.geom, f.geom), {e})) AS il,
                   r.length_m,
                   CASE WHEN r.length_m > 0 THEN
                     100.0 * ST_Length(ST_Transform(ST_Intersection(r.geom, f.geom), {e})) / r.length_m ELSE 0 END,
                   'geometric_exposure', f.confidence,
                   'ST_Intersection(road, flood_evidence) length in EPSG:{e}; evidence=' || f.extent_type
            FROM core.flood_extents f
            JOIN core.roads r ON ST_Intersects(r.geom, f.geom)
            WHERE f.in_study_area""")
        n = cur.rowcount
        c.commit()
    tracker.counts["road_exposure_rows"] = n
    return n


def compute_facility_exposure(tracker: RunTracker) -> int:
    buf = float(scoring_cfg()["exposure_buffer_m"])
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM analytics.facility_exposure")
        cur.execute("""
            INSERT INTO analytics.facility_exposure (facility_canonical_id, flood_canonical_id, distance_m,
                within_extent, confidence, derivation)
            SELECT fa.canonical_id, f.canonical_id,
                   ST_Distance(fa.geom::geography, f.geom::geography),
                   ST_Within(fa.geom, f.geom) OR (fa.footprint IS NOT NULL AND ST_Intersects(fa.footprint, f.geom)),
                   f.confidence,
                   'ST_DWithin(facility, flood_evidence, %s m) on geography; evidence=' || f.extent_type
            FROM core.flood_extents f
            JOIN core.facilities fa ON fa.geom && ST_Expand(f.geom, %s)
                 AND ST_DWithin(fa.geom::geography, f.geom::geography, %s)
            WHERE f.in_study_area AND fa.duplicate_of IS NULL""", (buf, _deg(buf), buf))
        n = cur.rowcount
        c.commit()
    tracker.counts["facility_exposure_rows"] = n
    return n


def compute_population_exposure(tracker: RunTracker) -> int:
    e = _epsg()
    with conn() as c, c.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM core.population_areas WHERE summary_level IN ('140','150')")
        n_areas = cur.fetchone()["n"]
        cur.execute("DELETE FROM analytics.population_exposure")
        if n_areas == 0:
            c.commit()
            tracker.issue("population_exposure_not_computed",
                          "no tract/block-group population areas with geometry: exposure not estimated")
            return 0
        cur.execute(f"""
            INSERT INTO analytics.population_exposure (geoid, flood_canonical_id, overlap_area_m2, area_fraction,
                estimated_exposed_population, method)
            SELECT p.geoid, f.canonical_id, ov.a, ov.a / NULLIF(ST_Area(ST_Transform(p.geom,{e})),0),
                   CASE WHEN p.total_population IS NULL THEN NULL
                        ELSE p.total_population * ov.a / NULLIF(ST_Area(ST_Transform(p.geom,{e})),0) END,
                   'area-weighted overlay (uniform population density assumption) EPSG:{e}'
            FROM core.flood_extents f
            JOIN core.population_areas p ON ST_Intersects(p.geom, f.geom)
            CROSS JOIN LATERAL (SELECT ST_Area(ST_Transform(ST_Intersection(p.geom, f.geom), {e})) AS a) ov
            WHERE f.in_study_area AND p.summary_level IN ('140','150')""")
        n = cur.rowcount
        cur.execute("DELETE FROM analytics.facility_population_area")
        cur.execute("""INSERT INTO analytics.facility_population_area (facility_canonical_id, geoid, relation)
                       SELECT fa.canonical_id, p.geoid, 'located_in'
                       FROM core.facilities fa JOIN core.population_areas p ON ST_Within(fa.geom, p.geom)
                       WHERE p.summary_level IN ('140','150') ON CONFLICT DO NOTHING""")
        c.commit()
    tracker.counts["population_exposure_rows"] = n
    return n


def compute_access_roads(tracker: RunTracker) -> int:
    radius = float(scoring_cfg()["access_road_radius_m"])
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM analytics.facility_access_roads")
        cur.execute("""
            INSERT INTO analytics.facility_access_roads (facility_canonical_id, road_canonical_id, distance_m,
                confidence, derivation)
            SELECT fa.canonical_id, r.canonical_id, d.dist,
                   GREATEST(0.2, 1 - d.dist / %s),
                   'road within ' || %s || ' m of facility point (candidate access road; not a verified driveway)'
            FROM core.facilities fa
            JOIN core.roads r ON r.geom && ST_Expand(fa.geom, %s)
                 AND ST_DWithin(r.geom::geography, fa.geom::geography, %s)
            CROSS JOIN LATERAL (SELECT ST_Distance(r.geom::geography, fa.geom::geography) AS dist) d
            WHERE fa.duplicate_of IS NULL""", (radius, radius, _deg(radius), radius))
        n = cur.rowcount
        c.commit()
    tracker.counts["facility_access_road_rows"] = n
    return n


def compute_accessibility(tracker: RunTracker, scenario: str = "all_in_study_area_evidence") -> int:
    """ESTIMATED accessibility impact: (a) share of candidate access roads geometrically exposed and
    (b) whether the facility's access roads become disconnected from the main road component when ALL
    exposed segments are removed (worst-case assumption: exposure = closure). Status is always 'estimated'."""
    import networkx as nx
    with conn() as c, c.cursor() as cur:
        cur.execute("""SELECT canonical_id,
                              ST_X(ST_StartPoint(ST_GeometryN(geom,1))) x0, ST_Y(ST_StartPoint(ST_GeometryN(geom,1))) y0,
                              ST_X(ST_EndPoint(ST_GeometryN(geom,ST_NumGeometries(geom)))) x1,
                              ST_Y(ST_EndPoint(ST_GeometryN(geom,ST_NumGeometries(geom)))) y1
                       FROM core.roads""")
        roads = cur.fetchall()
        cur.execute("SELECT DISTINCT road_canonical_id FROM analytics.road_exposure")
        exposed = {r["road_canonical_id"] for r in cur.fetchall()}
        cur.execute("SELECT facility_canonical_id, road_canonical_id FROM analytics.facility_access_roads")
        access = cur.fetchall()
    if not roads or not access:
        tracker.issue("accessibility_not_computed", "roads or facility access roads unavailable")
        return 0

    def node(x, y):  # ~0.1 m snapping tolerance for TIGER topology
        return (round(x, 6), round(y, 6))

    g_all, g_cut = nx.Graph(), nx.Graph()
    edge_nodes = {}
    for r in roads:
        a, b = node(r["x0"], r["y0"]), node(r["x1"], r["y1"])
        edge_nodes[r["canonical_id"]] = (a, b)
        g_all.add_edge(a, b)
        if r["canonical_id"] not in exposed:
            g_cut.add_edge(a, b)
    main_all = max(nx.connected_components(g_all), key=len)
    comps_cut = {n: i for i, comp in enumerate(nx.connected_components(g_cut)) for n in comp}
    main_cut_id = None
    if comps_cut:
        sizes: dict[int, int] = {}
        for n_, i in comps_cut.items():
            sizes[i] = sizes.get(i, 0) + 1
        main_cut_id = max(sizes, key=sizes.get)

    per_fac: dict[str, list[str]] = {}
    for a in access:
        per_fac.setdefault(a["facility_canonical_id"], []).append(a["road_canonical_id"])
    rows = []
    for fac, rids in per_fac.items():
        n_exp = sum(1 for r in rids if r in exposed)
        reachable_before = any(edge_nodes[r][0] in main_all for r in rids if r in edge_nodes)
        reachable_after = any(comps_cut.get(edge_nodes[r][0]) == main_cut_id or comps_cut.get(edge_nodes[r][1]) == main_cut_id
                              for r in rids if r in edge_nodes and r not in exposed)
        isolated = bool(reachable_before and not reachable_after)
        rows.append((fac, scenario, len(rids), n_exp, n_exp / len(rids), isolated, "estimated",
                     "TIGER line-endpoint topology (6-decimal snapping); exposed segments removed as worst case; "
                     "no turn restrictions, one-way or elevation data -> estimate, not verified access loss"))
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM analytics.accessibility WHERE scenario=%s", (scenario,))
        cur.executemany("""INSERT INTO analytics.accessibility (facility_canonical_id, scenario, access_roads_total,
            access_roads_exposed, exposed_fraction, isolated_from_main_network, status, method)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
        c.commit()
    tracker.counts["accessibility_rows"] = len(rows)
    tracker.counts["road_graph_nodes"] = g_all.number_of_nodes()
    tracker.counts["road_graph_edges"] = g_all.number_of_edges()
    return len(rows)


def run_spatial_analysis() -> dict:
    tracker = RunTracker("analysis", "spatial", {"buffer_m": scoring_cfg()["exposure_buffer_m"]})
    for step in (compute_road_exposure, compute_facility_exposure, compute_population_exposure,
                 compute_access_roads, compute_accessibility):
        try:
            step(tracker)
        except Exception as exc:
            log.exception("spatial step %s failed", step.__name__)
            tracker.add("failed")
            tracker.reject(step.__name__, type(exc).__name__, str(exc))
    return tracker.finish()
