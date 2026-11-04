"""Build or incrementally update the Neo4j graph from current PostGIS evidence."""
import _bootstrap  # noqa: F401
import json

from backend.graph.builder import sync_graph

print(json.dumps(sync_graph(), indent=2, default=str))
