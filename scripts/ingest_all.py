"""Step 3: ingest every discovered source into its workload-specific store.
Usage: python scripts/ingest_all.py [--only postgres|mongodb|influxdb]"""
import _bootstrap  # noqa: F401
import argparse
import json

from backend.services import pipeline

ap = argparse.ArgumentParser()
ap.add_argument("--only", choices=["postgres", "mongodb", "influxdb"])
a = ap.parse_args()
out = {}
for name, fn in [("postgres", pipeline.ingest_postgres), ("mongodb", pipeline.ingest_mongodb),
                 ("influxdb", pipeline.ingest_influxdb)]:
    if a.only in (None, name):
        out[name] = fn()
print(json.dumps(out, indent=2, default=str))
