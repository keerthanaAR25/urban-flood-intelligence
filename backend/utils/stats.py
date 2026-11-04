"""Statistics helpers for benchmarking and ranking-stability analysis."""
from __future__ import annotations

import math
from statistics import mean, median, stdev


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return s[int(k)]
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(values: list[float]) -> dict[str, float | int | None]:
    """Descriptive statistics. High percentiles are only reported with enough trials to be meaningful."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "std": None, "min": None, "max": None,
                "p50": None, "p90": None, "p95": None, "p99": None}
    return {
        "n": n, "mean": mean(values), "median": median(values),
        "std": stdev(values) if n > 1 else 0.0, "min": min(values), "max": max(values),
        "p50": percentile(values, 50),
        "p90": percentile(values, 90) if n >= 10 else None,
        "p95": percentile(values, 95) if n >= 20 else None,
        "p99": percentile(values, 99) if n >= 100 else None,
    }


def minmax(values: list[float | None]) -> list[float | None]:
    """Min-max normalize, preserving None. A constant positive vector maps to 1.0."""
    present = [v for v in values if v is not None]
    if not present:
        return [None] * len(values)
    lo, hi = min(present), max(present)
    if hi == lo:
        return [None if v is None else (1.0 if hi > 0 else 0.0) for v in values]
    return [None if v is None else (v - lo) / (hi - lo) for v in values]


def kendall_tau(a: list, b: list) -> float | None:
    """Kendall tau between two rankings (lists of ids in rank order), over their common items."""
    sb = set(b)
    common = [x for x in a if x in sb]
    n = len(common)
    if n < 2:
        return None
    pa = {x: i for i, x in enumerate(a)}
    pb = {x: i for i, x in enumerate(b)}
    conc = disc = 0
    for i in range(n):
        for j in range(i + 1, n):
            s = (pa[common[i]] - pa[common[j]]) * (pb[common[i]] - pb[common[j]])
            conc += s > 0
            disc += s < 0
    tot = conc + disc
    return (conc - disc) / tot if tot else None


def top_k_overlap(a: list, b: list, k: int) -> float | None:
    if not a or not b:
        return None
    k = min(k, len(a), len(b))
    return len(set(a[:k]) & set(b[:k])) / k
