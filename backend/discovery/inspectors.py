"""Per-format file inspectors. Each returns a JSON-serializable dict and never raises on bad data:
problems are recorded in an 'issues' list so that discovery always completes."""
from __future__ import annotations

import csv
import gzip
import io
import json
from pathlib import Path
from typing import Any

import pandas as pd

PREVIEW_ROWS = 5


def _open_text(path: Path):
    if path.suffix.lower() == ".gz":
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", errors="replace")
    return open(path, "r", encoding="utf-8-sig", errors="replace")


def inspect_delimited(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "table", "issues": []}
    try:
        with _open_text(path) as fh:
            head = "".join(fh.readline() for _ in range(80))
    except Exception as exc:
        return {"kind": "table", "issues": [f"unreadable: {exc}"]}
    lines = head.splitlines()
    comment_lines = [ln for ln in lines if ln.startswith("#")]
    body = [ln for ln in lines if not ln.startswith("#")]
    info["comment_lines"] = len(comment_lines)
    if not body:
        info["issues"].append("no data lines in first 80 lines")
        return info
    # USGS RDB: tab-delimited, '#' comments, a format line like '5s\t15s\t20d'
    if comment_lines and "\t" in body[0] and len(body) > 1 and all(
            tok and tok[-1] in "sdn" for tok in body[1].split("\t") if tok):
        info["format"] = "usgs_rdb"
        info["columns"] = body[0].split("\t")
        info["preview"] = [dict(zip(info["columns"], r.split("\t"))) for r in body[2:2 + PREVIEW_ROWS]]
        return info
    try:
        dialect = csv.Sniffer().sniff(body[0] + "\n" + (body[1] if len(body) > 1 else ""), delimiters=",\t;|")
        sep = dialect.delimiter
    except csv.Error:
        sep = ","
    info["format"] = "csv"
    info["delimiter"] = sep
    try:
        df = pd.read_csv(path, sep=sep, nrows=2000, dtype=str, comment=None, low_memory=False,
                         compression="infer", encoding_errors="replace")
    except Exception as exc:
        info["issues"].append(f"pandas could not parse: {exc}")
        return info
    info["columns"] = list(df.columns)
    info["sampled_rows"] = len(df)
    # Census data.census.gov exports carry a second header row of labels.
    if len(df) and str(df.iloc[0].get("GEO_ID", "")).strip().lower() in {"geography", "id"}:
        info["census_label_row"] = True
        info["column_labels"] = dict(zip(df.columns, df.iloc[0].tolist()))
        df = df.iloc[1:]
    info["preview"] = df.head(PREVIEW_ROWS).fillna("").to_dict(orient="records")
    info["missing_fraction"] = {c: round(float(df[c].isna().mean()), 4) for c in df.columns} if len(df) else {}
    info["row_count_estimate"] = _count_rows(path)
    return info


def _count_rows(path: Path, limit_bytes: int = 600_000_000) -> int | None:
    if path.stat().st_size > limit_bytes:
        return None
    n = 0
    with _open_text(path) as fh:
        for _ in fh:
            n += 1
    return max(n - 1, 0)


def inspect_excel(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "workbook", "issues": [], "sheets": {}}
    try:
        xl = pd.ExcelFile(path)
        for sheet in xl.sheet_names[:20]:
            df = xl.parse(sheet, nrows=50, dtype=str)
            info["sheets"][sheet] = {"columns": list(df.columns),
                                     "preview": df.head(PREVIEW_ROWS).fillna("").to_dict(orient="records")}
    except Exception as exc:
        info["issues"].append(f"cannot read workbook: {exc}")
    return info


def inspect_json(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "json", "issues": []}
    size = path.stat().st_size
    if size > 400_000_000:
        info["issues"].append("JSON larger than 400 MB: structure not fully parsed during discovery")
        return info
    try:
        with _open_text(path) as fh:
            doc = json.load(fh)
    except Exception as exc:
        # maybe newline-delimited JSON
        try:
            with _open_text(path) as fh:
                rows = [json.loads(next(fh)) for _ in range(5)]
            info.update(format="ndjson", preview=rows, keys=sorted(rows[0].keys()) if rows else [])
            return info
        except Exception:
            info["issues"].append(f"invalid JSON: {exc}")
            return info
    if isinstance(doc, dict) and doc.get("type") == "FeatureCollection":
        feats = doc.get("features") or []
        info["format"] = "geojson"
        info["feature_count"] = len(feats)
        gtypes: dict[str, int] = {}
        prop_keys: dict[str, int] = {}
        xs, ys = [], []
        no_geom = 0
        for f in feats:
            g = f.get("geometry")
            if not g:
                no_geom += 1
                continue
            gtypes[g.get("type", "?")] = gtypes.get(g.get("type", "?"), 0) + 1
            _collect_coords(g.get("coordinates"), xs, ys)
            for k in (f.get("properties") or {}):
                prop_keys[k] = prop_keys.get(k, 0) + 1
        info["geometry_types"] = gtypes
        info["features_without_geometry"] = no_geom
        info["property_keys"] = dict(sorted(prop_keys.items(), key=lambda kv: -kv[1])[:60])
        info["crs"] = (doc.get("crs") or {}).get("properties", {}).get("name", "EPSG:4326 (GeoJSON default)")
        if xs:
            info["bounds"] = [min(xs), min(ys), max(xs), max(ys)]
        info["preview"] = [f.get("properties") for f in feats[:PREVIEW_ROWS]]
        if no_geom:
            info["issues"].append(f"{no_geom} features have no geometry")
    elif isinstance(doc, list):
        info["format"] = "json_array"
        info["record_count"] = len(doc)
        info["preview"] = doc[:PREVIEW_ROWS]
    else:
        info["format"] = "json_object"
        info["top_level_keys"] = list(doc.keys())[:60] if isinstance(doc, dict) else []
        if isinstance(doc, dict) and "elements" in doc:  # raw Overpass JSON
            info["format"] = "overpass_json"
            info["record_count"] = len(doc["elements"])
    return info


def _collect_coords(c, xs, ys, cap: int = 200_000) -> None:
    if c is None or len(xs) > cap:
        return
    if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
        xs.append(float(c[0]))
        ys.append(float(c[1]))
    elif isinstance(c, (list, tuple)):
        for sub in c:
            _collect_coords(sub, xs, ys, cap)


SHAPEFILE_SIDECARS = {".shp", ".shx", ".dbf", ".prj"}


def inspect_shapefile(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "vector", "format": "shapefile", "issues": []}
    stem = path.with_suffix("")
    present = {s for s in SHAPEFILE_SIDECARS | {".cpg"} if stem.with_suffix(s).exists()}
    info["sidecars_present"] = sorted(present)
    missing = SHAPEFILE_SIDECARS - present
    if missing:
        info["issues"].append(f"missing sidecar files: {sorted(missing)}")
    try:
        import pyogrio
        meta = pyogrio.read_info(path)
        info["feature_count"] = int(meta.get("features", -1))
        info["geometry_type"] = meta.get("geometry_type")
        info["crs"] = meta.get("crs")
        info["fields"] = list(meta.get("fields", []))
        info["bounds_native"] = list(meta.get("total_bounds", [])) if meta.get("total_bounds") is not None else None
        import geopandas as gpd
        sample = gpd.read_file(path, rows=200)
        if sample.crs is not None:
            info["bounds"] = list(sample.to_crs(4326).total_bounds) if len(sample) else None
            full_b = info.get("bounds_native")
            if full_b:
                from pyproj import Transformer
                tr = Transformer.from_crs(sample.crs, 4326, always_xy=True)
                x0, y0 = tr.transform(full_b[0], full_b[1])
                x1, y1 = tr.transform(full_b[2], full_b[3])
                info["bounds"] = [x0, y0, x1, y1]
        else:
            info["issues"].append("no CRS (.prj missing or unreadable)")
        info["invalid_geometries_in_sample"] = int((~sample.geometry.is_valid).sum())
        info["empty_geometries_in_sample"] = int(sample.geometry.is_empty.sum())
        info["preview"] = sample.drop(columns="geometry").head(PREVIEW_ROWS).astype(str).to_dict(orient="records")
    except Exception as exc:
        info["issues"].append(f"cannot read shapefile: {exc}")
    return info


def inspect_raster(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "raster", "issues": []}
    try:
        import numpy as np
        import rasterio
        from rasterio.warp import transform_bounds
        with rasterio.open(path) as ds:
            info.update(
                driver=ds.driver, width=ds.width, height=ds.height, count=ds.count,
                dtypes=list(ds.dtypes), nodata=ds.nodata, crs=str(ds.crs) if ds.crs else None,
                resolution=list(ds.res), bounds_native=list(ds.bounds),
                band_descriptions=list(ds.descriptions),
            )
            if ds.crs:
                info["bounds"] = list(transform_bounds(ds.crs, "EPSG:4326", *ds.bounds))
            else:
                info["issues"].append("raster has no CRS")
            arr = ds.read(1, out_shape=(min(ds.height, 256), min(ds.width, 256)))
            finite = arr[np.isfinite(arr)] if arr.dtype.kind == "f" else arr.ravel()
            if finite.size:
                info["band1_stats"] = {"min": float(finite.min()), "max": float(finite.max()),
                                       "mean": float(finite.mean())}
                uniq = np.unique(finite)
                if uniq.size <= 10:
                    info["band1_unique_values"] = [float(u) for u in uniq]
    except Exception as exc:
        info["issues"].append(f"cannot read raster: {exc}")
    return info


def inspect_text(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        head = fh.read(3000)
    return {"kind": "text", "issues": [], "head": head}
