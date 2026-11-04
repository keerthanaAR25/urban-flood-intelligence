from backend.benchmarking.runner import compare
from backend.benchmarking.workloads import REGISTRY


def test_registry_covers_all_databases_and_categories():
    dbs = {w.database for w in REGISTRY.values()}
    cats = {w.category for w in REGISTRY.values()}
    assert {"postgres", "mongodb", "influxdb", "neo4j", "integration"} <= dbs
    assert {"temporal", "spatial", "graph", "document", "ingestion", "integration"} <= cats


def test_comparable_groups_pair_different_databases():
    groups = {}
    for w in REGISTRY.values():
        if w.comparable_group:
            groups.setdefault(w.comparable_group, set()).add(w.database)
    assert groups and all(len(v) >= 2 for v in groups.values())


def test_compare_only_executed_and_flags_row_mismatch():
    s = [{"comparable_group": "g", "scale": 1.0, "executed": True, "latency_ms_median": 2.0, "database": "a",
          "workload": "wa", "rows_returned": 10, "semantics_note": ""},
         {"comparable_group": "g", "scale": 1.0, "executed": True, "latency_ms_median": 4.0, "database": "b",
          "workload": "wb", "rows_returned": 9, "semantics_note": "differs"},
         {"comparable_group": "h", "scale": 1.0, "executed": False, "latency_ms_median": None, "database": "c",
          "workload": "wc", "rows_returned": None, "semantics_note": ""}]
    out = compare(s)
    assert len(out) == 1 and out[0]["ranking"][1]["ratio_to_fastest"] == 2.0 and out[0]["rows_match"] is False
