"""Timestamp normalization to UTC."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pandas as pd

# NOAA CZ_TIMEZONE examples: "CST-6", "EST-5", "PST-8", "AKST-9", "HST-10"
_TZ = re.compile(r"^[A-Z]{2,5}-?(\d{1,2})$")
_ABBREV = {"CST": "Etc/GMT+6", "CDT": "Etc/GMT+5", "EST": "Etc/GMT+5", "EDT": "Etc/GMT+4",
           "MST": "Etc/GMT+7", "MDT": "Etc/GMT+6", "PST": "Etc/GMT+8", "PDT": "Etc/GMT+7", "UTC": "UTC"}


def noaa_offset_hours(tz_code: str | None) -> int | None:
    if not tz_code or not isinstance(tz_code, str):
        return None
    m = _TZ.match(tz_code.strip().upper())
    return -int(m.group(1)) if m else None


def noaa_datetime_utc(yearmonth, day, hhmm, tz_code: str | None) -> datetime | None:
    """UTC datetime from NOAA BEGIN_YEARMONTH (YYYYMM), BEGIN_DAY, BEGIN_TIME (HHMM), CZ_TIMEZONE.
    Returns None (not a guess) when any component or the zone is unusable."""
    try:
        ym = str(int(float(yearmonth)))
        d = int(float(day))
        t = int(float(hhmm)) if hhmm not in (None, "") and not pd.isna(hhmm) else 0
        local = datetime(int(ym[:4]), int(ym[4:6]), d, t // 100, t % 100)
    except (TypeError, ValueError):
        return None
    off = noaa_offset_hours(tz_code)
    if off is None:
        return None
    return (local - timedelta(hours=off)).replace(tzinfo=timezone.utc)


def to_utc(value) -> datetime | None:
    """Parse an offset-aware timestamp to UTC. Naive timestamps return None (ambiguous)."""
    if value is None or value == "":
        return None
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError):
        return None
    if pd.isna(ts) or ts.tzinfo is None:
        return None
    return ts.tz_convert("UTC").to_pydatetime()


def localize_to_utc(value, tz_name: str | None) -> datetime | None:
    """Localize a naive timestamp in a named or abbreviated zone (e.g. USGS RDB tz_cd CST/CDT)."""
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError):
        return None
    if pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        return ts.tz_convert("UTC").to_pydatetime()
    if not tz_name:
        return None
    zone = _ABBREV.get(str(tz_name).upper(), tz_name)
    try:
        return ts.tz_localize(zone).tz_convert("UTC").to_pydatetime()
    except Exception:
        return None
