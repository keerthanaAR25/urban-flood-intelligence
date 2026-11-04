"""Bounded Cypher queries for traversal, dependency analysis and visualization."""
from __future__ import annotations

import time

from config.settings import database_cfg
from backend.core.errors import InvalidRequest
from backend.database.neo4j.connection import run


def _depth(d: int) -> int:
    mx = database_cfg()["neo4j"]["max_traversal_depth"]
    if not 1 <= d <= mx:
        raise InvalidRequest(f"depth must be between 1 and {mx}")
    return d


def _timed(cy: str, **p) -> dict:
    t = time.perf_counter()
    rows = run(cy, **p)
    return {"rows": rows, "count": len(rows), "elapsed_ms": round((time.perf_counter() - t) * 1000, 2), "cypher": cy}


def stats() -> dict:
    nodes = run("MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY n DESC")
    rels = run("MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY n DESC")
    deg = run("""MATCH (f:Facility) OPTIONAL MATCH (f)<-[r]-() WITH f, count(r) AS d
                 RETURN avg(d) AS avg_in_degree, max(d) AS max_in_degree, sum(CASE WHEN d=0 THEN 1 ELSE 0 END) AS isolated_facilities""")
    return {"nodes": nodes, "relationships": rels, "facility_degree": deg[0] if deg else {}}


def flood_to_facilities(flood_area_id: str | None = None, event_id: str | None = None, limit: int = 200) -> dict:
    """Facilities reached from flood evidence directly (AFFECTS) or via an exposed access road."""
    where = "TRUE"
    if flood_area_id:
        where = "fa.canonical_id = $fid"
    elif event_id:
        where = "EXISTS { MATCH (:StormEvent {canonical_id: $eid})-[:ASSOCIATED_WITH]->(fa) }"
    cy = f"""MATCH (fa:FloodArea) WHERE {where}
             CALL {{ WITH fa MATCH (fa)-[a:AFFECTS]->(f:Facility)
                     RETURN f, 'direct' AS via, null AS road, a.distance_m AS distance_m, a.confidence AS conf
                     UNION
                     WITH fa MATCH (fa)-[i:INTERSECTS]->(r:Road)-[p:PROVIDES_ACCESS_TO]->(f:Facility)
                     RETURN f, 'exposed_access_road' AS via, r.fullname AS road, p.distance_m AS distance_m,
                            i.confidence * p.confidence AS conf }}
             RETURN fa.canonical_id AS flood_area, fa.extent_type AS extent_type, f.canonical_id AS facility,
                    f.name AS name, f.facility_type AS type, via, road, distance_m, conf
             ORDER BY conf DESC LIMIT $limit"""
    return _timed(cy, fid=flood_area_id, eid=event_id, limit=min(limit, 2000))


def multi_hop(start_id: str, depth: int = 3, limit: int = 200) -> dict:
    d = _depth(depth)
    cy = f"""MATCH p=(s {{canonical_id: $sid}})-[*1..{d}]-(t)
             RETURN [n IN nodes(p) | coalesce(n.name, n.fullname, n.canonical_id)] AS path,
                    [r IN relationships(p) | type(r)] AS rels, length(p) AS hops,
                    reduce(c=1.0, r IN relationships(p) | c * coalesce(r.confidence, 1.0)) AS path_confidence
             ORDER BY hops, path_confidence DESC LIMIT $limit"""
    return _timed(cy, sid=start_id, limit=min(limit, 2000))


def facilities_multi_exposure(min_paths: int = 2, limit: int = 100) -> dict:
    cy = """MATCH (f:Facility)
            OPTIONAL MATCH (fa1:FloodArea)-[:AFFECTS]->(f)
            OPTIONAL MATCH (fa2:FloodArea)-[:INTERSECTS]->(r:Road)-[:PROVIDES_ACCESS_TO]->(f)
            WITH f, collect(DISTINCT fa1.canonical_id) + collect(DISTINCT fa2.canonical_id) AS areas,
                 count(DISTINCT r) AS exposed_access_roads
            WITH f, [a IN areas WHERE a IS NOT NULL] AS areas, exposed_access_roads
            WITH f, size(apoc_free_distinct(areas)) AS n_areas, exposed_access_roads
            WHERE n_areas + exposed_access_roads >= $m
            RETURN f.canonical_id AS facility, f.name AS name, f.facility_type AS type, n_areas,
                   exposed_access_roads ORDER BY n_areas DESC, exposed_access_roads DESC LIMIT $limit"""
    cy = cy.replace("size(apoc_free_distinct(areas))", "size(reduce(s=[], a IN areas | CASE WHEN a IN s THEN s ELSE s + a END))")
    return _timed(cy, m=min_paths, limit=min(limit, 1000))


def dependency_paths(facility_id: str, limit: int = 50) -> dict:
    """Critical dependency chain: StormEvent -> FloodArea -> Road -> Facility -> PopulationArea."""
    cy = """MATCH (f:Facility {canonical_id: $fid})
            OPTIONAL MATCH p1=(e:StormEvent)-[:ASSOCIATED_WITH]->(fa:FloodArea)-[:INTERSECTS]->(r:Road)-[:PROVIDES_ACCESS_TO]->(f)
            OPTIONAL MATCH p2=(fa2:FloodArea)-[:AFFECTS]->(f)
            OPTIONAL MATCH (f)-[:LOCATED_IN]->(pa:PopulationArea)
            WITH f, collect(DISTINCT p1)[..$limit] AS road_paths, collect(DISTINCT p2)[..$limit] AS direct_paths, pa
            RETURN f.name AS facility, size(road_paths) AS via_road_paths, size(direct_paths) AS direct_paths,
                   [p IN road_paths | [n IN nodes(p) | coalesce(n.name, n.fullname, n.canonical_id)]] AS road_chains,
                   pa.name AS population_area, pa.total_population AS population_area_total"""
    return _timed(cy, fid=facility_id, limit=min(limit, 500))


def graph_dependency_metrics() -> dict[str, dict]:
    """Per-facility graph indicators used by the priority score."""
    rows = run("""MATCH (f:Facility)
                  OPTIONAL MATCH (fa:FloodArea)-[:AFFECTS]->(f)
                  OPTIONAL MATCH (fb:FloodArea)-[:INTERSECTS]->(r:Road)-[:PROVIDES_ACCESS_TO]->(f)
                  WITH f, collect(DISTINCT fa.canonical_id) AS a, collect(DISTINCT fb.canonical_id) AS b,
                       count(DISTINCT r) AS exposed_access_roads
                  RETURN f.canonical_id AS facility,
                         size(reduce(s=[], x IN a + b | CASE WHEN x IN s THEN s ELSE s + x END)) AS distinct_flood_areas,
                         exposed_access_roads""")
    return {r["facility"]: r for r in rows}


def neighborhood(node_id: str, depth: int = 1, limit: int = 150) -> dict:
    d = _depth(depth)
    cy = f"""MATCH p=(s {{canonical_id: $sid}})-[*1..{d}]-(t) WITH p LIMIT $limit
             UNWIND relationships(p) AS r
             WITH DISTINCT r, startNode(r) AS a, endNode(r) AS b
             RETURN a.canonical_id AS src, labels(a) AS src_labels, coalesce(a.name, a.fullname, a.canonical_id) AS src_name,
                    b.canonical_id AS dst, labels(b) AS dst_labels, coalesce(b.name, b.fullname, b.canonical_id) AS dst_name,
                    type(r) AS rel, r.confidence AS confidence, r.derivation AS derivation"""
    return _timed(cy, sid=node_id, limit=min(limit, 1000))


def find_node(canonical_id: str) -> list[dict]:
    return run("MATCH (n {canonical_id: $cid}) RETURN labels(n) AS labels, properties(n) AS props", cid=canonical_id)


def consistency_check() -> list[dict]:
    """Compare PostGIS evidence counts with Neo4j relationship counts."""
    from backend.graph.builder import REL_ENDPOINTS, relationship_sets
    expected = {k: len(v) for k, v in relationship_sets().items()}
    out = []
    for rtype in REL_ENDPOINTS:
        observed = run(f"MATCH ()-[r:{rtype}]->() RETURN count(r) AS n")[0]["n"]
        out.append({"check": f"rel:{rtype}", "expected_from_postgres": expected.get(rtype, 0),
                    "observed_in_neo4j": observed, "discrepancy": observed - expected.get(rtype, 0)})
    return out
