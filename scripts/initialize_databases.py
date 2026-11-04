"""Step 2: create PostGIS schema, MongoDB collection/validator/indexes, InfluxDB bucket, Neo4j constraints."""
import _bootstrap  # noqa: F401
import json

from backend.services.pipeline import initialize_databases

print(json.dumps(initialize_databases(), indent=2, default=str))
