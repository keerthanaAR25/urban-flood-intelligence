"""Independent health checks for the four databases (each checked separately)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor


def all_health() -> dict:
    from backend.database.influxdb.connection import health as ih
    from backend.database.mongodb.connection import health as mh
    from backend.database.neo4j.connection import health as nh
    from backend.database.postgres.connection import health as ph
    checks = {"postgres": ph, "mongodb": mh, "influxdb": ih, "neo4j": nh}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {k: ex.submit(f) for k, f in checks.items()}
        out = {}
        for k, f in futs.items():
            try:
                out[k] = f.result(timeout=20)
            except Exception as exc:
                out[k] = {"status": "error", "error": str(exc)}
    return out
