"""Benchmark runner: warm-up, repeated measured trials, per-trial raw results, environment capture."""
from __future__ import annotations

import json
import platform
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from config.settings import benchmarks_cfg, get_settings
from backend.benchmarking.workloads import REGISTRY
from backend.core.logging_setup import get_logger
from backend.utils.stats import summarize

log = get_logger(__name__)


def prepare_mirrors() -> dict:
    """Copy MongoDB event documents into bench.storm_event_docs (PostgreSQL JSONB alternative)."""
    from psycopg.types.json import Jsonb
    from backend.database.mongodb.connection import events
    from backend.database.postgres.connection import conn
    docs = list(events().find({}))
    with conn() as c, c.cursor() as cur:
        cur.execute("TRUNCATE bench.storm_event_docs")
        cur.executemany("INSERT INTO bench.storm_event_docs (doc_id, doc) VALUES (%s,%s)",
                        [(d["_id"], Jsonb(json.loads(json.dumps(d, default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o)))))
                         for d in docs])
        c.commit()
    return {"mirrored_event_docs": len(docs)}


def environment() -> dict:
    env: dict[str, Any] = {"python": sys.version.split()[0], "platform": platform.platform(),
                           "machine": platform.machine(), "processor": platform.processor(),
                           "run_mode": get_settings().run_mode, "captured_at": datetime.now(timezone.utc).isoformat()}
    from backend.monitoring.health import all_health
    env["databases"] = all_health()
    try:
        from backend.database.postgres.repository import counts, index_status
        env["postgres_counts"] = counts()
        env["postgres_indexes"] = [i["indexname"] for i in index_status()]
    except Exception as exc:
        env["postgres_counts"] = {"error": str(exc)}
    try:
        from backend.database.mongodb.repository import collection_stats, index_info
        env["mongo_stats"] = collection_stats()
        env["mongo_indexes"] = list(index_info().keys())
    except Exception as exc:
        env["mongo_stats"] = {"error": str(exc)}
    try:
        from backend.graph.queries import stats
        env["neo4j_stats"] = stats()
    except Exception as exc:
        env["neo4j_stats"] = {"error": str(exc)}
    return env


def run_experiment(workload_ids: list[str] | None = None, scales: list[float] | None = None,
                   warmup: int | None = None, repetitions: int | None = None, persist: bool = True) -> dict:
    cfg = benchmarks_cfg()["defaults"]
    warmup = cfg["warmup"] if warmup is None else warmup
    reps = cfg["repetitions"] if repetitions is None else repetitions
    scales = scales or benchmarks_cfg()["scales"][get_settings().run_mode][-1:]
    ids = workload_ids or [w for w in REGISTRY if not REGISTRY[w].id.startswith("int_")]
    unknown = [i for i in ids if i not in REGISTRY]
    if unknown:
        raise ValueError(f"unknown workloads: {unknown}")
    if not 0 <= warmup <= 20 or not 1 <= reps <= 200:
        raise ValueError("warmup must be 0-20 and repetitions 1-200")
    exp_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    trials, summaries = [], []
    env = environment()
    for wid in ids:
        w = REGISTRY[wid]
        n_reps = min(reps, w.default_reps) if w.default_reps else reps
        for scale in scales:
            try:
                ctx = w.prepare(scale) if w.prepare else {}
            except Exception as exc:
                summaries.append(_summary(exp_id, w, scale, [], n_reps, f"NOT EXECUTED (preparation failed): {exc}"))
                continue
            lat, errors, rows = [], [], None
            for i in range(warmup + n_reps):
                is_w = i < warmup
                t = time.perf_counter()
                try:
                    rows = w.run(ctx)
                    ms = (time.perf_counter() - t) * 1000
                    ok, err = True, None
                except Exception as exc:
                    ms, ok, err = None, False, f"{type(exc).__name__}: {exc}"[:500]
                trials.append({"experiment_id": exp_id, "workload": wid, "database": w.database, "scale": scale,
                               "trial_no": i, "is_warmup": is_w, "latency_ms": ms, "rows_returned": rows if ok else None,
                               "succeeded": ok, "error": err})
                if not is_w:
                    (lat.append(ms) if ok else errors.append(err))
                if not ok and i == 0 and "unreachable" in (err or "").lower():
                    break  # database down: do not hammer; reported as not executed
            note = None if lat else f"NOT EXECUTED: {errors[0] if errors else 'no successful trial'}"
            summaries.append(_summary(exp_id, w, scale, lat, n_reps, note, errors, rows))
    out = {"experiment_id": exp_id, "config": {"workloads": ids, "scales": scales, "warmup": warmup, "repetitions": reps},
           "environment": env, "summaries": summaries, "comparisons": compare(summaries), "trials": trials}
    if persist:
        _persist(out)
    return out


def _summary(exp_id, w, scale, lat, reps, note=None, errors=None, rows=None) -> dict:
    s = summarize(lat)
    attempted = len(lat) + len(errors or [])
    return {"experiment_id": exp_id, "workload": w.id, "database": w.database, "category": w.category,
            "comparable_group": w.comparable_group, "description": w.description, "semantics_note": w.semantics_note,
            "scale": scale, "executed": not note, "note": note, "rows_returned": rows,
            "trials_attempted": attempted,
            "failure_rate": (len(errors or []) / attempted) if attempted else None,
            "throughput_rows_per_s": (rows / (s["median"] / 1000)) if rows and s["median"] else None,
            **{f"latency_ms_{k}": v for k, v in s.items()}}


def compare(summaries: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for s in summaries:
        if s["comparable_group"] and s["executed"]:
            groups.setdefault((s["comparable_group"], s["scale"]), []).append(s)
    out = []
    for (g, scale), items in groups.items():
        if len(items) < 2:
            continue
        items = sorted(items, key=lambda x: x["latency_ms_median"])
        base = items[0]
        out.append({"group": g, "scale": scale,
                    "ranking": [{"database": i["database"], "workload": i["workload"],
                                 "median_ms": i["latency_ms_median"], "rows": i["rows_returned"],
                                 "ratio_to_fastest": i["latency_ms_median"] / base["latency_ms_median"]
                                 if base["latency_ms_median"] else None} for i in items],
                    "rows_match": len({i["rows_returned"] for i in items}) == 1,
                    "semantics_note": " ".join({i["semantics_note"] for i in items if i["semantics_note"]})})
    return out


def _persist(out: dict) -> None:
    d = get_settings().resolved_results_root() / "benchmarks"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"experiment_{out['experiment_id']}.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    pd.DataFrame(out["trials"]).to_csv(d / f"trials_{out['experiment_id']}.csv", index=False)
    pd.DataFrame(out["summaries"]).to_csv(d / f"summary_{out['experiment_id']}.csv", index=False)
    try:
        from backend.database.postgres.connection import conn
        with conn() as c, c.cursor() as cur:
            cur.executemany("""INSERT INTO bench.results (experiment_id, workload, database, scale, trial_no, is_warmup,
                               latency_ms, rows_returned, succeeded, error) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            [(t["experiment_id"], t["workload"], t["database"], t["scale"], t["trial_no"], t["is_warmup"],
                              t["latency_ms"], t["rows_returned"], t["succeeded"], t["error"]) for t in out["trials"]])
            c.commit()
    except Exception as exc:
        log.warning("benchmark trials not persisted to PostgreSQL: %s", exc)


def list_experiments() -> list[dict]:
    d = get_settings().resolved_results_root() / "benchmarks"
    out = []
    for p in sorted(d.glob("experiment_*.json"), reverse=True):
        with open(p, "r", encoding="utf-8") as fh:
            e = json.load(fh)
        out.append({"experiment_id": e["experiment_id"], "config": e["config"],
                    "executed": sum(1 for s in e["summaries"] if s["executed"]), "total": len(e["summaries"])})
    return out


def load_experiment(exp_id: str) -> dict:
    import re
    if not re.fullmatch(r"[0-9TZ\-a-f]+", exp_id):
        raise ValueError("invalid experiment id")
    p = get_settings().resolved_results_root() / "benchmarks" / f"experiment_{exp_id}.json"
    with open(p, "r", encoding="utf-8") as fh:
        return json.load(fh)
