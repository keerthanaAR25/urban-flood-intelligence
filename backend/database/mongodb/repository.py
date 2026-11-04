"""MongoDB event queries: filtering, text search, aggregations, quality report."""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from backend.database.mongodb.connection import events

MAX_LIMIT = 1000
PROJECTION_LIST = {"raw": 0, "episode_narrative": 0}


def _filter(event_type: str | None = None, start: datetime | None = None, end: datetime | None = None,
            state: str | None = None, county: str | None = None, min_damage: float | None = None,
            text: str | None = None, has_location: bool | None = None,
            bbox: list[float] | None = None) -> dict:
    f: dict[str, Any] = {}
    if event_type:
        f["event_type"] = event_type
    if start or end:
        f["begin_time_utc"] = {k: v for k, v in (("$gte", start), ("$lte", end)) if v}
    if state:
        f["state"] = state.upper()
    if county:
        f["cz_name"] = {"$regex": f"^{re.escape(county.upper())}"}
    if min_damage is not None:
        f["damage_property_usd"] = {"$gte": float(min_damage)}
    if text:
        f["$text"] = {"$search": text}
    if has_location is not None:
        f["location"] = {"$exists": has_location}
    if bbox:
        f["location"] = {"$geoWithin": {"$box": [[bbox[0], bbox[1]], [bbox[2], bbox[3]]]}}
    return f


def search(limit: int = 50, offset: int = 0, **filters) -> dict:
    t = time.perf_counter()
    q = _filter(**filters)
    col = events()
    total = col.count_documents(q)
    cur = col.find(q, PROJECTION_LIST).sort("begin_time_utc", -1).skip(max(0, offset)).limit(min(limit, MAX_LIMIT))
    docs = list(cur)
    return {"total": total, "count": len(docs), "items": docs, "elapsed_ms": round((time.perf_counter() - t) * 1000, 2),
            "query": {k: str(v) for k, v in q.items()}}


def get(doc_id: str) -> dict | None:
    return events().find_one({"$or": [{"_id": doc_id}, {"event_id": doc_id}]})


def stats() -> dict:
    t = time.perf_counter()
    col = events()
    by_type = list(col.aggregate([
        {"$group": {"_id": "$event_type", "n": {"$sum": 1}, "damage_usd": {"$sum": {"$ifNull": ["$damage_property_usd", 0]}},
                    "damage_known": {"$sum": {"$cond": [{"$ne": ["$damage_property_usd", None]}, 1, 0]}},
                    "deaths": {"$sum": {"$add": [{"$ifNull": ["$deaths.direct", 0]}, {"$ifNull": ["$deaths.indirect", 0]}]}}}},
        {"$sort": {"n": -1}}]))
    by_month = list(col.aggregate([
        {"$match": {"begin_time_utc": {"$ne": None}}},
        {"$group": {"_id": {"y": {"$year": "$begin_time_utc"}, "m": {"$month": "$begin_time_utc"},
                            "type": "$event_type"}, "n": {"$sum": 1}}},
        {"$sort": {"_id.y": 1, "_id.m": 1}}]))
    return {"total": col.estimated_document_count(), "by_type": by_type,
            "by_month": [{"year": r["_id"]["y"], "month": r["_id"]["m"], "event_type": r["_id"]["type"], "n": r["n"]}
                         for r in by_month],
            "elapsed_ms": round((time.perf_counter() - t) * 1000, 2)}


def quality_report() -> dict:
    col = events()
    total = col.estimated_document_count()
    fields = ["event_type", "begin_time_utc", "end_time_utc", "location", "damage_property_usd", "event_narrative",
              "episode_id", "cz_name"]
    missing = {f: col.count_documents({"$or": [{f: {"$exists": False}}, {f: None}]}) for f in fields}
    inconsistent_dates = col.count_documents({"$expr": {"$lt": ["$end_time_utc", "$begin_time_utc"]}})
    issues = list(col.aggregate([{"$unwind": "$quality.issues"},
                                 {"$group": {"_id": "$quality.issues", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}]))
    return {"total": total, "missing_by_field": missing, "inconsistent_dates": inconsistent_dates,
            "issue_counts": issues}


def index_info() -> dict:
    return events().index_information()


def flood_events_for_integration(event_types: list[str]) -> list[dict]:
    return list(events().find({"event_type": {"$in": event_types}},
                               {"_id": 1, "event_id": 1, "event_type": 1, "begin_time_utc": 1, "end_time_utc": 1,
                                "location": 1, "end_location": 1, "cz_name": 1, "damage_property_usd": 1}))


def collection_stats() -> dict:
    s = events().database.command("collStats", events().name)
    return {"count": s.get("count"), "size_bytes": s.get("size"), "storage_bytes": s.get("storageSize"),
            "index_bytes": s.get("totalIndexSize")}
