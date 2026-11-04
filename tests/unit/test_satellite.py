import numpy as np

from backend.satellite.sen1floods11 import confusion, grouped_split, metrics_from_confusion, otsu_mask, pair_chips, tune_threshold


def test_pairing_and_split(dataset_root):
    paths = list((dataset_root / "S1hand-satellite-MLDL").glob("*.tif"))
    chips, problems = pair_chips(paths)
    assert len(chips) == 6 and not problems
    split, method = grouped_split(sorted(chips), 42, {"train": 0.6, "val": 0.2, "test": 0.2})
    assert "fallback" in method                       # only 2 events -> explicit leakage warning
    assert not set(split["train"]) & set(split["test"])


def test_grouped_split_has_no_event_leakage():
    ids = [f"{e}_{i}" for e in ("A", "B", "C", "D", "E") for i in range(3)]
    split, method = grouped_split(ids, 1, {"train": 0.6, "val": 0.2, "test": 0.2})
    ev = {k: {c.split("_")[0] for c in v} for k, v in split.items()}
    assert method == "grouped_by_event"
    assert not ev["train"] & ev["test"] and not ev["train"] & ev["val"]


def test_metrics_and_nodata():
    label = np.array([[1, 1, 0, -1]])
    pred = np.array([[1, 0, 0, 1]], dtype=bool)
    cm = confusion(pred, label)
    assert cm.tolist() == [[1, 0], [1, 1]]               # nodata pixel excluded
    m = metrics_from_confusion(cm)
    assert m["water"]["precision"] == 1.0 and m["water"]["recall"] == 0.5
    assert abs(m["water"]["iou"] - 0.5) < 1e-9


def test_thresholds():
    vv = np.array([[-20, -19, -5, -6]], dtype="float32")
    lb = np.array([[1, 1, 0, 0]])
    t, f1 = tune_threshold([(vv, lb)])
    assert f1 == 1.0 and -19 < t <= -6
    big = np.repeat(vv, 5, axis=1)                      # >= 10 valid pixels required by design
    assert otsu_mask(big).tolist() == [[True] * 10 + [False] * 10]
    assert not otsu_mask(vv).any()                      # too few pixels: refuses to threshold
