"""Shared API helpers: JSON-safe conversion, bbox parsing, safe export paths."""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from bson import ObjectId

from backend.core.errors import InvalidRequest

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")


def jsonable(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [jsonable(v) for v in o]
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, ObjectId):
        return str(o)
    if hasattr(o, "item") and callable(o.item):
        try:
            return o.item()
        except Exception:
            return str(o)
    return o


def parse_bbox(bbox: str | None) -> list[float] | None:
    if not bbox:
        return None
    try:
        vals = [float(x) for x in bbox.split(",")]
    except ValueError as exc:
        raise InvalidRequest("bbox must be 'minLon,minLat,maxLon,maxLat'") from exc
    if len(vals) != 4 or not (-180 <= vals[0] < vals[2] <= 180 and -90 <= vals[1] < vals[3] <= 90):
        raise InvalidRequest("bbox must be 'minLon,minLat,maxLon,maxLat' with min < max")
    return vals


def safe_child(base: Path, name: str) -> Path:
    """Resolve a file name inside base, rejecting path traversal."""
    if not _SAFE_NAME.match(name) or name.startswith("."):
        raise InvalidRequest("invalid file name")
    p = (base / name).resolve()
    if base.resolve() not in p.parents:
        raise InvalidRequest("path traversal rejected")
    return p


def features(rows: list[dict], geom_key: str = "geometry") -> dict:
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": r.get(geom_key),
         "properties": {k: jsonable(v) for k, v in r.items() if k != geom_key}} for r in rows if r.get(geom_key)]}
