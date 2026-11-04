"""NOAA Storm Events -> MongoDB (idempotent bulk upserts keyed on canonical id)."""
from __future__ import annotations

from pathlib import Path

from pymongo import ReplaceOne
from pymongo.errors import BulkWriteError
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import datasets_cfg, get_settings
from backend.core.logging_setup import get_logger
from backend.database.mongodb.connection import events, initialize
from backend.discovery.inventory import files_for
from backend.ingestion.noaa_parser import iter_documents
from backend.ingestion.tracking import RunTracker

log = get_logger(__name__)


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, max=20), reraise=True)
def _flush(col, ops: list) -> tuple[int, int]:
    try:
        res = col.bulk_write(ops, ordered=False)
        return res.upserted_count, res.modified_count + res.matched_count - res.modified_count
    except BulkWriteError as bwe:
        # document-level failures are not retried; surfaced to the dead-letter log by caller
        raise


def ingest_storm_events(paths: list[Path] | None = None) -> dict:
    cfg = datasets_cfg()
    paths = paths if paths is not None else files_for("noaa_storm_events")
    scope = cfg["noaa"]["scope"]
    tracker = RunTracker("ingest", "noaa_storm_events", {"files": [p.name for p in paths], "scope": scope})
    if not paths:
        return tracker.finish("failed", "no NOAA Storm Events file discovered")
    initialize()
    col = events()
    max_rows = 20000 if get_settings().run_mode == "sample" else None
    sa = cfg["study_area"]
    for path in paths:
        ops: list[ReplaceOne] = []
        out_of_scope = 0
        seen: set[str] = set()
        for doc, issues, row_no, in_scope in iter_documents(path, scope, sa["noaa_state"], sa["noaa_county_names"],
                                                            cfg["noaa"]["chunk_rows"], max_rows):
            tracker.add("input")
            if not in_scope:
                out_of_scope += 1
                continue
            if doc is None:
                tracker.reject(f"{path.name}#{row_no}", "invalid_record", "; ".join(issues))
                continue
            if doc["_id"] in seen:
                tracker.add("duplicated")
                continue
            seen.add(doc["_id"])
            for i in issues:
                tracker.issue("quality_warning", i)
            tracker.add("accepted")
            tracker.add("transformed")
            ops.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
            if len(ops) >= 1000:
                _write(col, ops, tracker)
                ops = []
        if ops:
            _write(col, ops, tracker)
        tracker.counts["out_of_study_area_skipped"] = tracker.counts.get("out_of_study_area_skipped", 0) + out_of_scope
    return tracker.finish()


def _write(col, ops: list, tracker: RunTracker) -> None:
    try:
        _flush(col, ops)
        tracker.add("loaded", len(ops))
    except BulkWriteError as bwe:
        errs = bwe.details.get("writeErrors", [])
        tracker.add("loaded", len(ops) - len(errs))
        tracker.add("failed", len(errs))
        for e in errs[:500]:
            tracker.reject(str(e.get("op", {}).get("_id")), "mongo_write_error", e.get("errmsg", "")[:500])
