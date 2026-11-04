"""Sen1Floods11 flood-extent extraction (PPT slide 21: 'ML/DL - flood-extent extraction where required').

Method (deliberately interpretable baselines, justified by the small hand-labelled chip set):
  M0  Otsu thresholding of VV backscatter per chip (unsupervised; no labels needed).
  M1  Global VV(dB) threshold tuned on TRAIN chips to maximize water-class F1, chosen on VAL, reported on TEST.
Sen1Floods11 S1Hand chips: band1=VV, band2=VH in dB (float32), 512x512 at 10 m. LabelHand: -1 nodata,
0 not-water, 1 water. Splits are grouped BY EVENT (country) to prevent leakage between spatially
autocorrelated tiles; if fewer than 3 events exist the split falls back to chips with an explicit warning.
A deep model (e.g. U-Net) is NOT trained: with tens of chips it cannot be evaluated independently."""
from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from config.settings import datasets_cfg, get_settings
from backend.core.logging_setup import get_logger
from backend.discovery.classifier import SEN1_RE
from backend.discovery.inventory import files_for
from backend.ingestion.tracking import RunTracker
from backend.utils.ids import canonical_id

log = get_logger(__name__)


def pair_chips(paths: list[Path]) -> tuple[dict[str, dict[str, Path]], list[str]]:
    chips: dict[str, dict[str, Path]] = defaultdict(dict)
    for p in paths:
        m = SEN1_RE.search(p.name)
        if not m:
            continue
        kind = m.group("kind").lower()
        kind = "s1" if kind in ("s1hand", "s1") else "label" if kind == "labelhand" else kind
        chips[f"{m.group('event')}_{m.group('chip')}"][kind] = p
    problems = [f"{cid}: image without hand label" for cid, d in chips.items() if "s1" in d and "label" not in d]
    problems += [f"{cid}: label without S1 image" for cid, d in chips.items() if "label" in d and "s1" not in d]
    return dict(chips), problems


def check_compatibility(s1: Path, label: Path) -> str | None:
    import rasterio
    with rasterio.open(s1) as a, rasterio.open(label) as b:
        if a.shape != b.shape:
            return f"shape mismatch {a.shape} vs {b.shape}"
        if a.crs != b.crs:
            return f"CRS mismatch {a.crs} vs {b.crs}"
        if not np.allclose(np.array(a.transform)[:6], np.array(b.transform)[:6]):
            return "geotransform mismatch"
        if a.count < 1:
            return "S1 image has no bands"
    return None


def grouped_split(chip_ids: list[str], seed: int, fractions: dict[str, float]) -> tuple[dict[str, list[str]], str]:
    events = sorted({c.split("_")[0] for c in chip_ids})
    rng = random.Random(seed)
    if len(events) >= 3:
        rng.shuffle(events)
        n = len(events)
        n_test = max(1, round(n * fractions["test"]))
        n_val = max(1, round(n * fractions["val"]))
        test_e, val_e = set(events[:n_test]), set(events[n_test:n_test + n_val])
        split = {"train": [], "val": [], "test": []}
        for c in chip_ids:
            e = c.split("_")[0]
            split["test" if e in test_e else "val" if e in val_e else "train"].append(c)
        return split, "grouped_by_event"
    ids = sorted(chip_ids)
    rng.shuffle(ids)
    n = len(ids)
    n_test = max(1, round(n * fractions["test"]))
    n_val = max(1, round(n * fractions["val"])) if n >= 3 else 0
    return ({"test": ids[:n_test], "val": ids[n_test:n_test + n_val], "train": ids[n_test + n_val:]},
            "chip_level_fallback (fewer than 3 events: spatial leakage between chips is possible)")


def _read(chip: dict[str, Path]) -> tuple[np.ndarray, np.ndarray | None, Any]:
    import rasterio
    cfg = datasets_cfg()["sen1floods11"]
    with rasterio.open(chip["s1"]) as ds:
        vv = ds.read(cfg["vv_band"]).astype("float32")
        meta = {"crs": ds.crs, "transform": ds.transform, "shape": vv.shape}
    vv[~np.isfinite(vv)] = np.nan
    label = None
    if "label" in chip:
        with rasterio.open(chip["label"]) as ds:
            label = ds.read(1).astype("int16")
    return vv, label, meta


def otsu_mask(vv: np.ndarray) -> np.ndarray:
    from skimage.filters import threshold_otsu
    valid = np.isfinite(vv)
    if valid.sum() < 10:
        return np.zeros_like(vv, dtype=bool)
    t = threshold_otsu(vv[valid])
    return valid & (vv < t)  # water = low backscatter


def confusion(pred: np.ndarray, label: np.ndarray, nodata: int = -1) -> np.ndarray:
    v = label != nodata
    p, y = pred[v].astype(int), label[v].astype(int)
    return np.array([[np.sum((y == 0) & (p == 0)), np.sum((y == 0) & (p == 1))],
                     [np.sum((y == 1) & (p == 0)), np.sum((y == 1) & (p == 1))]], dtype=np.int64)


def metrics_from_confusion(cm: np.ndarray) -> dict[str, Any]:
    cm = np.asarray(cm).astype(np.int64)
    out: dict[str, Any] = {"confusion_matrix": {"labels": ["not_water", "water"], "rows=true,cols=pred": cm.tolist()}}
    for k, name in enumerate(["not_water", "water"]):
        tp = int(cm[k, k])
        fp = int(cm[:, k].sum()) - tp
        fn = int(cm[k, :].sum()) - tp
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        f1 = 2 * prec * rec / (prec + rec) if prec and rec else (0.0 if prec is not None and rec is not None else None)
        iou = tp / (tp + fp + fn) if tp + fp + fn else None
        out[name] = {"precision": prec, "recall": rec, "f1": f1, "iou": iou, "support": int(cm[k, :].sum())}
    total = int(cm.sum())
    out["accuracy"] = float(np.trace(cm) / total) if total else None
    out["mean_iou"] = float(np.mean([out[n]["iou"] for n in ("not_water", "water") if out[n]["iou"] is not None])) \
        if total else None
    return {k: (float(v) if isinstance(v, (np.floating,)) else v) for k, v in out.items()}


def tune_threshold(train: list[tuple[np.ndarray, np.ndarray]], grid: np.ndarray | None = None) -> tuple[float, float]:
    grid = grid if grid is not None else np.arange(-30, 0.01, 0.25)
    vals = np.concatenate([vv[(lb != -1) & np.isfinite(vv)] for vv, lb in train])
    labs = np.concatenate([lb[(lb != -1) & np.isfinite(vv)] for vv, lb in train])
    best_t, best_f1 = float(grid[0]), -1.0
    for t in grid:
        p = vals < t
        tp = np.sum(p & (labs == 1)); fp = np.sum(p & (labs == 0)); fn = np.sum(~p & (labs == 1))
        f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else 0.0
        if f1 > best_f1:
            best_t, best_f1 = float(t), float(f1)
    return best_t, best_f1


def run_pipeline(paths: list[Path] | None = None, load_to_postgis: bool = True) -> dict:
    cfg = datasets_cfg()["sen1floods11"]
    paths = paths if paths is not None else files_for("sen1floods11")
    tracker = RunTracker("satellite", "sen1floods11", {"seed": cfg["seed"]})
    out_dir = get_settings().resolved_results_root() / "models" / "sen1floods11"
    out_dir.mkdir(parents=True, exist_ok=True)
    if not paths:
        return tracker.finish("failed", "no Sen1Floods11 rasters discovered")
    chips, problems = pair_chips(paths)
    for p in problems:
        tracker.issue("pairing", p)
    if get_settings().run_mode == "sample":
        keep = sorted(chips)[: cfg["sample_mode_max_chips"]]
        chips = {k: chips[k] for k in keep}
    tracker.add("input", len(chips))
    labelled = {}
    for cid, d in chips.items():
        if "s1" in d and "label" in d:
            err = check_compatibility(d["s1"], d["label"])
            if err:
                tracker.reject(cid, "incompatible_pair", err)
                continue
            labelled[cid] = d
    report: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "run_mode": get_settings().run_mode,
                              "chips_total": len(chips), "chips_labelled_compatible": len(labelled),
                              "pairing_problems": problems[:100], "seed": cfg["seed"],
                              "methods": {"M0": "per-chip Otsu threshold on VV (dB)",
                                          "M1": "global VV threshold tuned on train (max water F1), reported on test"}}
    selected_threshold = None
    if len(labelled) >= 3:
        split, split_method = grouped_split(sorted(labelled), cfg["seed"], cfg["split"])
        report["split"] = {"method": split_method, **{k: v for k, v in split.items()}}
        if "fallback" in split_method:
            tracker.issue("split_warning", split_method)
        data = {c: _read(labelled[c]) for c in labelled}
        train = [(data[c][0], data[c][1]) for c in split["train"]]
        t_train, f1_train = tune_threshold(train)
        if split["val"]:
            cands = np.arange(t_train - 2, t_train + 2.01, 0.25)
            val = [(data[c][0], data[c][1]) for c in split["val"]]
            t_val, f1_val = tune_threshold(val, cands)
            selected_threshold = t_val
            report["M1_tuning"] = {"train_threshold_db": t_train, "train_f1": f1_train,
                                   "val_selected_threshold_db": t_val, "val_f1": f1_val}
        else:
            selected_threshold = t_train
            report["M1_tuning"] = {"train_threshold_db": t_train, "train_f1": f1_train, "val": "not available"}
        for name, fn in [("M0_otsu", lambda vv: otsu_mask(vv)),
                         ("M1_tuned_threshold", lambda vv: np.isfinite(vv) & (vv < selected_threshold))]:
            cm = np.zeros((2, 2), dtype=np.int64)
            per_chip = {}
            for c in split["test"]:
                vv, lb, _ = data[c]
                cmc = confusion(fn(vv), lb)
                cm += cmc
                per_chip[c] = metrics_from_confusion(cmc)["water"]
            report[f"test_{name}"] = metrics_from_confusion(cm) | {"per_chip_water": per_chip}
        tracker.add("accepted", len(labelled))
    else:
        report["evaluation"] = ("NOT PERFORMED: fewer than 3 compatible image/label pairs. Precision, recall, F1 and "
                                "IoU cannot be reported. Masks below are unvalidated Otsu outputs.")
        tracker.issue("no_evaluation", report["evaluation"])

    # export georeferenced masks + polygons for every chip with an image
    import rasterio
    from rasterio.features import shapes
    from shapely.geometry import shape as shp
    from shapely.ops import unary_union
    from pyproj import Transformer
    from shapely.ops import transform as stransform
    records = []
    conf = datasets_cfg()["flood_evidence"]["sar_extent_confidence"]
    mask_dir = out_dir / "masks"
    mask_dir.mkdir(exist_ok=True)
    for cid, d in chips.items():
        if "s1" not in d:
            continue
        vv, _, meta = _read(d)
        mask = (np.isfinite(vv) & (vv < selected_threshold)) if selected_threshold is not None else otsu_mask(vv)
        method = "M1_tuned_threshold" if selected_threshold is not None else "M0_otsu_unvalidated"
        with rasterio.open(mask_dir / f"{cid}_water_mask.tif", "w", driver="GTiff", height=mask.shape[0],
                           width=mask.shape[1], count=1, dtype="uint8", crs=meta["crs"], transform=meta["transform"],
                           nodata=255) as ds:
            m8 = mask.astype("uint8")
            m8[~np.isfinite(vv)] = 255
            ds.write(m8, 1)
        polys = [shp(g) for g, v in shapes(mask.astype("uint8"), mask=mask, transform=meta["transform"]) if v == 1]
        if not polys or meta["crs"] is None:
            continue
        geom = unary_union(polys)
        if str(meta["crs"]).upper() not in ("EPSG:4326", "OGC:CRS84"):
            tr = Transformer.from_crs(meta["crs"], 4326, always_xy=True)
            geom = stransform(tr.transform, geom)
        records.append({"canonical_id": canonical_id("flood_area", "sen1floods11", cid), "extent_type": "sar_derived",
                        "source_ref": cid, "confidence": conf,
                        "derivation": f"Sen1Floods11 {cid} VV {method}"
                                      + (f" threshold={selected_threshold:.2f} dB" if selected_threshold is not None else ""),
                        "geom": geom})
    tracker.add("transformed", len(records))
    in_area = 0
    if load_to_postgis and records:
        from backend.ingestion.postgres_ingest import upsert_flood_extents
        from backend.database.postgres.connection import query
        n = upsert_flood_extents(records, tracker)
        tracker.add("loaded", n)
        in_area = query("SELECT count(*) n FROM core.flood_extents WHERE extent_type='sar_derived' AND in_study_area")[0]["n"]
        if in_area == 0:
            tracker.issue("outside_study_area", "no SAR-derived extent intersects Harris County: SAR extents are stored "
                                                "for method validation but excluded from impact analysis")
    report["exported_masks"] = len(list(mask_dir.glob("*.tif")))
    report["polygons_loaded"] = len(records)
    report["sar_extents_in_study_area"] = in_area
    with open(out_dir / "evaluation.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)
    with open(out_dir / "model_config.json", "w", encoding="utf-8") as fh:
        json.dump({"selected_threshold_db": selected_threshold, "seed": cfg["seed"], "split": cfg["split"],
                   "vv_band": cfg["vv_band"]}, fh, indent=2)
    summary = tracker.finish()
    return summary | {"evaluation": report}
