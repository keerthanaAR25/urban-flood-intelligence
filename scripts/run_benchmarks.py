"""Step 7: empirical benchmarks. Usage:
  python scripts/run_benchmarks.py --prepare                       # mirror MongoDB events to PostgreSQL JSONB
  python scripts/run_benchmarks.py --reps 10 --warmup 2 --scales 0.1 0.25 0.5 1.0
  python scripts/run_benchmarks.py --workloads ts_range_influx ts_range_pg
  python scripts/run_benchmarks.py --integration                   # also run integration-overhead workloads"""
import _bootstrap  # noqa: F401
import argparse
import json

from backend.benchmarking.runner import prepare_mirrors, run_experiment
from backend.benchmarking.workloads import REGISTRY

ap = argparse.ArgumentParser()
ap.add_argument("--prepare", action="store_true")
ap.add_argument("--workloads", nargs="*")
ap.add_argument("--scales", nargs="*", type=float)
ap.add_argument("--reps", type=int)
ap.add_argument("--warmup", type=int)
ap.add_argument("--integration", action="store_true")
a = ap.parse_args()
if a.prepare:
    try:
        print(json.dumps(prepare_mirrors()))
    except Exception as exc:
        print(f"mirror preparation failed: {exc}")
ids = a.workloads or [w for w in REGISTRY if a.integration or not w.startswith("int_")]
r = run_experiment(ids, a.scales, a.warmup, a.reps)
for s in r["summaries"]:
    print(f"{s['workload']:<32} {s['database']:<12} scale={s['scale']:<5} "
          + (f"median={s['latency_ms_median']:.2f} ms  n={s['latency_ms_n']}" if s["executed"] else s["note"][:90]))
print(f"\nExperiment {r['experiment_id']} -> results/benchmarks/")
