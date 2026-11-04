"""Step 6: spatial analysis (optional re-run) + priority ranking with sensitivity analysis.
Usage: python scripts/run_analysis.py [--skip-spatial] [--weights flood_exposure=0.4 criticality=0.2 ...]"""
import _bootstrap  # noqa: F401
import argparse
import json

from backend.geospatial.spatial_analysis import run_spatial_analysis
from backend.prioritization.engine import run_ranking

ap = argparse.ArgumentParser()
ap.add_argument("--skip-spatial", action="store_true")
ap.add_argument("--weights", nargs="*", default=[])
a = ap.parse_args()
if not a.skip_spatial:
    print(json.dumps(run_spatial_analysis(), indent=2, default=str))
w = {k: float(v) for k, v in (x.split("=") for x in a.weights)} or None
r = run_ranking(w)
print(json.dumps({k: v for k, v in r.items() if k not in ("results", "factor_correlations")} |
                 {"top10": [{k2: x[k2] for k2 in ("rank", "name", "facility_type", "score", "evidence_completeness")}
                            for x in r["results"][:10]]}, indent=2, default=str))
print(f"Ranking CSV: results/rankings/ranking_{r['ranking_run_id']}.csv")
