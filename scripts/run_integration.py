"""Step 5: cross-model integration (event sync, temporal alignment, spatial derivation, graph sync, reconciliation).
Usage: python scripts/run_integration.py [--steps sync_events temporal_alignment ...]"""
import _bootstrap  # noqa: F401
import argparse
import json

from backend.integration.engine import run_integration

ap = argparse.ArgumentParser()
ap.add_argument("--steps", nargs="*")
a = ap.parse_args()
print(json.dumps(run_integration(a.steps or None), indent=2, default=str))
