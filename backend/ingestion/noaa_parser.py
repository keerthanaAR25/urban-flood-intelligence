"""NOAA NCEI Storm Events 'details' file parsing -> flexible event documents.

Column names are discovered from the actual header (never assumed). Original row values are preserved
under `raw`; normalized fields are added alongside. Lat/lon are only set when present and valid."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from backend.utils.ids import canonical_id
from backend.utils.timeutils import noaa_datetime_utc

_DAMAGE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([KMBH]?)\s*$", re.I)
_MULT = {"": 1, "H": 100, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}


def parse_damage(v: Any) -> float | None:
    """'25.00K' -> 25000.0 ; '' -> None (unknown, NOT zero)."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    m = _DAMAGE.match(str(v))
    if not m:
        return None
    return float(m.group(1)) * _MULT[m.group(2).upper()]


def _num(v: Any) -> float | None:
    try:
        x = float(v)
        return None if pd.isna(x) else x
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    x = _num(v)
    return int(x) if x is not None else None


def _valid_latlon(lat: float | None, lon: float | None) -> bool:
    return lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0)


def row_to_document(row: dict[str, Any], source_file: str, row_number: int) -> tuple[dict | None, list[str]]:
    """Return (document, issues). Document None => reject."""
    issues: list[str] = []
    r = {k.upper(): (None if (v is None or (isinstance(v, float) and pd.isna(v)) or v == "") else v)
         for k, v in row.items()}
    event_id = r.get("EVENT_ID")
    if event_id is None:
        return None, ["missing EVENT_ID"]
    event_id = str(_int(event_id) if _int(event_id) is not None else event_id)
    tz = r.get("CZ_TIMEZONE")
    begin = noaa_datetime_utc(r.get("BEGIN_YEARMONTH"), r.get("BEGIN_DAY"), r.get("BEGIN_TIME"), tz)
    end = noaa_datetime_utc(r.get("END_YEARMONTH"), r.get("END_DAY"), r.get("END_TIME"), tz)
    if begin is None:
        issues.append("begin time unparseable or timezone unknown")
    if begin and end and end < begin:
        issues.append("end time before begin time")
    blat, blon = _num(r.get("BEGIN_LAT")), _num(r.get("BEGIN_LON"))
    elat, elon = _num(r.get("END_LAT")), _num(r.get("END_LON"))
    doc: dict[str, Any] = {
        "_id": canonical_id("storm_event", "noaa", event_id),
        "event_id": event_id,
        "episode_id": str(_int(r.get("EPISODE_ID"))) if _int(r.get("EPISODE_ID")) is not None else None,
        "event_type": r.get("EVENT_TYPE"),
        "state": r.get("STATE"), "state_fips": _int(r.get("STATE_FIPS")),
        "cz_type": r.get("CZ_TYPE"), "cz_fips": _int(r.get("CZ_FIPS")), "cz_name": r.get("CZ_NAME"),
        "wfo": r.get("WFO"), "source": r.get("SOURCE"), "flood_cause": r.get("FLOOD_CAUSE"),
        "begin_time_utc": begin, "end_time_utc": end, "timezone_code": tz,
        "injuries": {"direct": _int(r.get("INJURIES_DIRECT")), "indirect": _int(r.get("INJURIES_INDIRECT"))},
        "deaths": {"direct": _int(r.get("DEATHS_DIRECT")), "indirect": _int(r.get("DEATHS_INDIRECT"))},
        "damage_property_usd": parse_damage(r.get("DAMAGE_PROPERTY")),
        "damage_crops_usd": parse_damage(r.get("DAMAGE_CROPS")),
        "magnitude": _num(r.get("MAGNITUDE")), "magnitude_type": r.get("MAGNITUDE_TYPE"),
        "episode_narrative": r.get("EPISODE_NARRATIVE"), "event_narrative": r.get("EVENT_NARRATIVE"),
        "raw": {k: v for k, v in row.items() if v is not None and not (isinstance(v, float) and pd.isna(v)) and v != ""},
        "provenance": {"source_file": source_file, "row_number": row_number, "source_system": "NOAA NCEI Storm Events",
                       "ingested_at": datetime.now(timezone.utc).isoformat()},
        "quality": {"issues": issues},
    }
    if _valid_latlon(blat, blon):
        doc["location"] = {"type": "Point", "coordinates": [blon, blat]}
        if _valid_latlon(elat, elon):
            doc["end_location"] = {"type": "Point", "coordinates": [elon, elat]}
    else:
        doc["quality"]["issues"].append("no valid begin coordinates")
    return doc, issues


def iter_documents(path: Path, scope: str, state: str, county_names: list[str], chunk_rows: int,
                   max_rows: int | None = None) -> Iterator[tuple[dict | None, list[str], int, bool]]:
    """Yield (doc, issues, row_number, in_scope). Reads CSV / CSV.GZ in chunks; Excel via pandas."""
    if path.suffix.lower() in (".xlsx", ".xls"):
        chunks = [pd.read_excel(path, dtype=str, nrows=max_rows)]
    else:
        chunks = pd.read_csv(path, dtype=str, chunksize=chunk_rows, keep_default_na=False,
                             compression="infer", encoding_errors="replace", nrows=max_rows)
    # Whole-word match: "HARRIS" must match "HARRIS" / "COASTAL HARRIS" but NOT "HARRISON".
    county_res = [re.compile(rf"\b{re.escape(c.upper())}\b") for c in county_names]
    n = 0
    for chunk in chunks:
        chunk.columns = [c.strip().upper() for c in chunk.columns]
        for rec in chunk.to_dict(orient="records"):
            n += 1
            in_scope = True
            if scope == "study_area":
                st = str(rec.get("STATE") or "").upper()
                cz = str(rec.get("CZ_NAME") or "").upper()
                in_scope = st == state.upper() and any(rx.search(cz) for rx in county_res)
            if not in_scope:
                yield None, [], n, False
                continue
            doc, issues = row_to_document(rec, path.name, n)
            yield doc, issues, n, True
