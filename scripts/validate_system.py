"""End-to-end validation report: health, data presence per store, integration status, ranking, tests.
Writes results/reports/verification_<timestamp>.json. Never marks a check passed without evidence."""
import _bootstrap  # noqa: F401
import json
import subprocess
import sys
from datetime import datetime, timezone

from config.settings import get_settings
from backend.monitoring.health import all_health

checks = []


def check(name, fn):
    try:
        ok, evidence = fn()
        checks.append({"check": name, "status": "PASS" if ok else "FAIL", "evidence": evidence})
    except Exception as exc:
        checks.append({"check": name, "status": "NOT VERIFIED", "evidence": f"{type(exc).__name__}: {exc}"[:400]})


h = all_health()
for db in ("postgres", "mongodb", "influxdb", "neo4j"):
    check(f"{db} reachable", lambda db=db: (h[db].get("status") == "up", h[db]))


def pg_data():
    from backend.database.postgres.repository import counts
    c = counts()
    return c["roads"] > 0 and c["facilities"] > 0, c


def mongo_data():
    from backend.database.mongodb.repository import stats
    s = stats()
    return s["total"] > 0, {"documents": s["total"]}


def influx_data():
    from backend.database.influxdb.repository import catalog
    c = catalog()
    return len(c["sites"]) > 0, c


def graph_data():
    from backend.graph.queries import stats
    s = stats()
    return sum(r["n"] for r in s["relationships"]) > 0, s


def inventory():
    from backend.discovery.inventory import load_inventory
    inv = load_inventory()
    return inv is not None and inv.get("file_count", 0) > 0, {k: v["status"] for k, v in (inv or {}).get("sources", {}).items()}


def ranking():
    from backend.prioritization.engine import latest_run
    r = latest_run()
    return r is not None and r["n_ranked"] > 0, {k: r[k] for k in ("ranking_run_id", "n_ranked", "n_withheld", "warnings")} if r else None


def integration():
    from backend.database.postgres.connection import query
    r = query("SELECT status, counts, message FROM integ.integration_runs WHERE stage='integration' ORDER BY started_at DESC LIMIT 1")
    return bool(r) and r[0]["status"] == "succeeded", r[0] if r else "no integration run recorded"


for name, fn in [("datasets discovered", inventory), ("postgres has roads+facilities", pg_data),
                 ("mongodb has events", mongo_data), ("influxdb has observations", influx_data),
                 ("neo4j has relationships", graph_data), ("latest integration run succeeded", integration),
                 ("ranking produced ranked facilities", ranking)]:
    check(name, fn)

if "--with-tests" in sys.argv:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "--tb=no"], capture_output=True, text=True, cwd=str(_bootstrap.ROOT))
    tail = p.stdout.strip().splitlines()[-1] if p.stdout else p.stderr[-300:]
    checks.append({"check": "automated test suite", "status": "PASS" if p.returncode == 0 else "FAIL", "evidence": tail})

report = {"generated_at": datetime.now(timezone.utc).isoformat(), "run_mode": get_settings().run_mode, "checks": checks}
out = get_settings().resolved_results_root() / "reports"
out.mkdir(parents=True, exist_ok=True)
path = out / f"verification_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
path.write_text(json.dumps(report, indent=2, default=str))
for c in checks:
    print(f"[{c['status']:<12}] {c['check']}")
print(f"\nReport: {path}")
