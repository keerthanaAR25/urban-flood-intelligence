"""Canonical identifiers shared by all four databases.

Format:  uf:<entity_type>:<source_system>:<source_id>
The same source record always yields the same canonical id (deterministic => idempotent reruns)."""
from __future__ import annotations

import hashlib
import re

_SAFE = re.compile(r"[^A-Za-z0-9_.\-/]")
ENTITY_TYPES = {"road", "facility", "population_area", "station", "storm_event", "flood_area", "boundary"}


def canonical_id(entity_type: str, source_system: str, source_id: str | int) -> str:
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"unknown entity_type {entity_type!r}")
    sid = str(source_id).strip()
    if not sid or sid.lower() in {"nan", "none", "null"}:
        raise ValueError("source_id must be a real, non-empty identifier")
    return f"uf:{entity_type}:{_SAFE.sub('_', source_system.lower())}:{_SAFE.sub('_', sid)}"


def parse_canonical_id(cid: str) -> dict[str, str]:
    parts = cid.split(":", 3)
    if len(parts) != 4 or parts[0] != "uf":
        raise ValueError(f"not a canonical id: {cid!r}")
    return {"entity_type": parts[1], "source_system": parts[2], "source_id": parts[3]}


def content_hash(*parts: object) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:24]


def file_sha256(path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
