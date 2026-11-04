"""Mandatory dataset discovery (PPT objective O1 / prompt Part 4).

Recursively inventories DATA_ROOT, inspects each file by format, classifies its source by content,
checks study-area coverage, detects duplicates and missing dependencies, and assigns a readiness
status. Output: results/inventory/inventory.json + inventory.csv + quality report."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from config.settings import datasets_cfg, get_settings
from backend.core.logging_setup import get_logger
from backend.discovery import inspectors
from backend.discovery.classifier import SEN1_RE, TARGET_DB, classify, coverage_status
from backend.utils.ids import file_sha256

log = get_logger(__name__)

SIDECAR_ONLY = {".shx", ".dbf", ".prj", ".cpg", ".xml", ".sbn", ".sbx", ".qix", ".iso", ".aux"}


def _inspect(path: Path) -> dict[str, Any]:
    suf = "".join(path.suffixes[-2:]).lower() if path.suffix.lower() == ".gz" else path.suffix.lower()
    if suf in (".csv", ".csv.gz", ".tsv", ".rdb", ".rdb.gz") or (suf == ".txt" and _looks_tabular(path)):
        return inspectors.inspect_delimited(path)
    if suf in (".xlsx", ".xlsm", ".xls"):
        return inspectors.inspect_excel(path)
    if suf in (".json", ".geojson", ".json.gz", ".geojson.gz"):
        return inspectors.inspect_json(path)
    if suf == ".shp":
        return inspectors.inspect_shapefile(path)
    if suf in (".tif", ".tiff"):
        return inspectors.inspect_raster(path)
    if suf == ".txt":
        return inspectors.inspect_text(path)
    if path.suffix.lower() in SIDECAR_ONLY or path.name.endswith((".shp.iso", ".shp.ea.iso", ".shp.xml")):
        return {"kind": "sidecar", "issues": []}
    return {"kind": "unknown", "issues": [f"unsupported extension {path.suffix}"]}


def _looks_tabular(path: Path) -> bool:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = [fh.readline() for _ in range(40)]
    except OSError:
        return False
    data = [ln for ln in lines if ln and not ln.startswith("#")]
    return bool(data) and ("\t" in data[0] or data[0].count(",") >= 2)


def discover(data_root: Path | None = None, hash_files: bool = True) -> dict[str, Any]:
    settings = get_settings()
    root = Path(data_root) if data_root else settings.resolved_data_root()
    started = datetime.now(timezone.utc)
    if not root.exists():
        report = {"data_root": str(root), "exists": False, "files": [], "sources": {},
                  "generated_at": started.isoformat(),
                  "remediation": "Set DATA_ROOT in .env to the folder that contains your dataset folders."}
        _write(report)
        return report

    files: list[dict[str, Any]] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = str(path.relative_to(root)).replace("\\", "/")
        stat = path.stat()
        rec: dict[str, Any] = {
            "path": rel, "folder": str(Path(rel).parent), "name": path.name,
            "extension": "".join(path.suffixes[-2:]).lower() if path.suffix.lower() == ".gz" else path.suffix.lower(),
            "size_bytes": stat.st_size,
            "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        }
        try:
            info = _inspect(path)
        except Exception as exc:  # inspection must never abort discovery
            info = {"kind": "error", "issues": [f"inspection failed: {exc}"]}
        rec["info"] = info
        rec["source"] = classify(rel, info) if info.get("kind") not in ("sidecar",) else "sidecar"
        rec["target_database"] = TARGET_DB.get(rec["source"])
        rec["coverage"] = coverage_status(rec["source"], info, rel) if rec["source"] != "sidecar" else None
        if hash_files and stat.st_size < 2_000_000_000:
            rec["sha256"] = file_sha256(path)
        files.append(rec)

    # duplicates by content hash
    by_hash: dict[str, list[str]] = defaultdict(list)
    for f in files:
        if f.get("sha256"):
            by_hash[f["sha256"]].append(f["path"])
    duplicates = [paths for paths in by_hash.values() if len(paths) > 1]
    dup_set = {p for group in duplicates for p in group[1:]}
    for f in files:
        f["duplicate_of"] = next((g[0] for g in duplicates if f["path"] in g[1:]), None)

    sources = _source_readiness(files, dup_set)
    report = {
        "data_root": str(root), "exists": True, "generated_at": started.isoformat(),
        "run_mode": settings.run_mode, "file_count": len(files),
        "total_bytes": sum(f["size_bytes"] for f in files),
        "duplicates": duplicates, "files": files, "sources": sources,
        "study_area": datasets_cfg()["study_area"]["name"],
    }
    _write(report)
    log.info("discovery: %d files, %d sources, %d duplicate groups", len(files), len(sources), len(duplicates))
    return report


def _source_readiness(files: list[dict], dup_set: set[str]) -> dict[str, dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for f in files:
        if f["source"] != "sidecar" and f["path"] not in dup_set:
            groups[f["source"]].append(f)
    out: dict[str, dict] = {}
    for source, fs in groups.items():
        issues = [i for f in fs for i in f["info"].get("issues", [])]
        outside = [f["path"] for f in fs if (f.get("coverage") or {}).get("in_study_area") is False]
        status = "READY"
        notes: list[str] = []
        if source in ("unrecognized", "table_other", "vector_other", "geojson_other", "json_other",
                      "text_other", "raster_other"):
            status = "UNRECOGNIZED"
            notes.append("content did not match any supported source schema; inspect manually")
        elif issues:
            status = "READY_WITH_WARNINGS"
        if outside and len(outside) == len(fs):
            status = "OUTSIDE_STUDY_AREA"
            notes.append("no file of this source intersects the Harris County study area; it can be used for "
                         "method development/validation only and is excluded from Harris County impact analysis")
        elif outside:
            notes.append(f"{len(outside)} file(s) fall outside the study area and will be excluded from impact analysis")
        if source == "sen1floods11":
            kinds = defaultdict(set)
            for f in fs:
                m = SEN1_RE.search(f["name"])
                if m:
                    kinds[m.group("kind").lower()].add(f"{m.group('event')}_{m.group('chip')}")
            images = kinds.get("s1hand", set()) | kinds.get("s1", set())
            labels = kinds.get("labelhand", set())
            paired = images & labels
            notes.append(f"S1 images: {len(images)}, hand labels: {len(labels)}, paired chips: {len(paired)}")
            if images and not labels:
                status = "MISSING_DEPENDENCY" if status != "OUTSIDE_STUDY_AREA" else status
                notes.append("no LabelHand rasters found: supervised evaluation (precision/recall/F1/IoU) is "
                             "impossible. Download the matching v1.1/data/flood_events/HandLabeled/LabelHand chips.")
            events = sorted({c.split("_")[0] for c in images})
            notes.append(f"events present: {events}")
        if source == "acs_b01003":
            prev = (fs[0]["info"].get("preview") or [])
            geoids = [str(r.get("GEO_ID", "")) for r in prev]
            levels = {g[:3] for g in geoids if g}
            level_names = {"050": "county", "140": "census tract", "150": "block group", "040": "state"}
            notes.append(f"geography summary levels in sample: {[level_names.get(l, l) for l in levels]}")
            rows = fs[0]["info"].get("row_count_estimate")
            if "050" in levels and rows is not None and rows <= 2:
                notes.append("ACS file holds county-level total(s) only: sub-county population exposure cannot be "
                             "estimated. Download B01003 for all tracts in Harris County plus TIGER tract shapefile.")
            has_tracts = any(f2["source"] in ("tiger_tracts", "tiger_blockgroups") for f2 in files)
            if "140" in levels and not has_tracts:
                status = "MISSING_DEPENDENCY"
                notes.append("tract-level ACS present but no TIGER tract shapefile found to supply geometries")
        if source == "tiger_roads":
            notes.append("TIGER roads are line features without turn restrictions/one-way data: network analysis "
                         "is limited to topological connectivity (estimated, not verified accessibility)")
        out[source] = {
            "status": status, "file_count": len(fs), "bytes": sum(f["size_bytes"] for f in fs),
            "files": [f["path"] for f in fs][:200], "target_database": TARGET_DB.get(source),
            "issues": issues[:50], "notes": notes,
        }
    expected = ["noaa_storm_events", "usgs_timeseries", "tiger_roads", "acs_b01003", "osm_facilities", "sen1floods11"]
    for src in expected:
        if src not in out:
            out[src] = {"status": "MISSING", "file_count": 0, "bytes": 0, "files": [],
                        "target_database": TARGET_DB.get(src), "issues": [],
                        "notes": ["no file with matching content was found under DATA_ROOT"]}
    return out


def _write(report: dict) -> None:
    out_dir = get_settings().resolved_results_root() / "inventory"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "inventory.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)
    rows = [{k: v for k, v in f.items() if k not in ("info", "coverage")} |
            {"issues": "; ".join(f["info"].get("issues", [])),
             "in_study_area": (f.get("coverage") or {}).get("in_study_area")}
            for f in report.get("files", [])]
    pd.DataFrame(rows).to_csv(out_dir / "inventory.csv", index=False)
    pd.DataFrame([{"source": k, **{kk: (v if not isinstance(v, list) else " | ".join(map(str, v)))
                                   for kk, v in val.items()}}
                  for k, val in report.get("sources", {}).items()]).to_csv(out_dir / "readiness.csv", index=False)


def load_inventory() -> dict | None:
    path = get_settings().resolved_results_root() / "inventory" / "inventory.json"
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def files_for(source: str, inventory: dict | None = None) -> list[Path]:
    inv = inventory or load_inventory() or discover()
    root = Path(inv["data_root"])
    return [root / f["path"] for f in inv.get("files", [])
            if f["source"] == source and not f.get("duplicate_of")]
