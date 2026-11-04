"""Neo4j driver and schema (constraints/indexes)."""
from __future__ import annotations

import threading

from neo4j import Driver, GraphDatabase
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from config.settings import get_settings
from backend.core.errors import DatabaseUnavailable

_DRIVER: Driver | None = None
_LOCK = threading.Lock()

LABELS = ["StormEvent", "FloodArea", "Road", "Facility", "PopulationArea", "Station"]
CONSTRAINTS = [f"CREATE CONSTRAINT {l.lower()}_cid IF NOT EXISTS FOR (n:{l}) REQUIRE n.canonical_id IS UNIQUE"
               for l in LABELS]
INDEXES = [
    "CREATE INDEX facility_type IF NOT EXISTS FOR (n:Facility) ON (n.facility_type)",
    "CREATE INDEX flood_extent_type IF NOT EXISTS FOR (n:FloodArea) ON (n.extent_type)",
    "CREATE INDEX event_type IF NOT EXISTS FOR (n:StormEvent) ON (n.event_type)",
    "CREATE INDEX event_begin IF NOT EXISTS FOR (n:StormEvent) ON (n.begin_time_utc)",
]


def driver() -> Driver:
    global _DRIVER
    s = get_settings()
    with _LOCK:
        if _DRIVER is None:
            _DRIVER = GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password.get_secret_value()),
                                           connection_timeout=10, max_transaction_retry_time=30)
    try:
        _DRIVER.verify_connectivity()
    except (ServiceUnavailable, Neo4jError, OSError) as exc:
        raise DatabaseUnavailable(f"Neo4j unreachable: {exc}",
                                  remediation="Start Neo4j (docker compose up -d neo4j); check NEO4J_URI/USER/PASSWORD") from exc
    return _DRIVER


def run(cypher: str, **params) -> list[dict]:
    with driver().session() as s:
        return [r.data() for r in s.run(cypher, **params)]


def initialize() -> dict:
    with driver().session() as s:
        for stmt in CONSTRAINTS + INDEXES:
            s.run(stmt)
    return {"constraints": len(CONSTRAINTS), "indexes": len(INDEXES)}


def health() -> dict:
    try:
        d = driver()
        info = run("CALL dbms.components() YIELD name, versions, edition RETURN name, versions[0] AS version, edition")
        return {"status": "up", **(info[0] if info else {})}
    except DatabaseUnavailable as exc:
        return {"status": "down", "error": exc.message, "remediation": exc.remediation}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
