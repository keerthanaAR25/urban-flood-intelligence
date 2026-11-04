"""Step 1: recursively inventory DATA_ROOT and report dataset readiness.
Usage: python scripts/discover_datasets.py [--data-root PATH] [--no-hash]"""
import _bootstrap  # noqa: F401
import argparse
import json

from backend.discovery.inventory import discover

ap = argparse.ArgumentParser()
ap.add_argument("--data-root")
ap.add_argument("--no-hash", action="store_true", help="skip SHA-256 (faster; disables duplicate detection)")
a = ap.parse_args()
r = discover(a.data_root, hash_files=not a.no_hash)
print(json.dumps({"data_root": r["data_root"], "files": r.get("file_count"), "duplicates": r.get("duplicates"),
                  "sources": {k: {"status": v["status"], "files": v["file_count"], "notes": v["notes"]}
                              for k, v in r.get("sources", {}).items()}}, indent=2, default=str))
print("\nWritten: results/inventory/inventory.json, inventory.csv, readiness.csv")
