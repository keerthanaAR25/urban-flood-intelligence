"""Explainable, evidence-based multi-factor priority score (PPT objectives O5, O6).

score(f) = sum_i w_i * x_i(f) / sum_i w_i     over factors i AVAILABLE for facility f   (x_i in [0,1])
evidence_completeness(f) = sum_{available} w_i / sum_all w_i
A facility is WITHHELD (not ranked) if a required factor is missing or completeness < threshold.
Missing factors are never imputed; they are excluded and reported."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from backend.utils.stats import kendall_tau, top_k_overlap

FACTORS = ["flood_exposure", "environmental_severity", "access_impact", "criticality", "population_context",
           "graph_dependency"]
FACTOR_LABELS = {
    "flood_exposure": "Flood exposure (proximity x evidence confidence)",
    "environmental_severity": "Observed gauge severity (peak percentile)",
    "access_impact": "Estimated access-road impact",
    "criticality": "Facility-type criticality (configured)",
    "population_context": "Population of containing area (not population served)",
    "graph_dependency": "Distinct flood areas linked in graph",
}


@dataclass
class Candidate:
    facility_id: str
    name: str | None
    facility_type: str
    factors: dict[str, float | None]
    evidence: dict[str, Any] = field(default_factory=dict)


def validate_weights(weights: dict[str, float]) -> dict[str, float]:
    unknown = set(weights) - set(FACTORS)
    if unknown:
        raise ValueError(f"unknown factors in weights: {sorted(unknown)}")
    w = {k: float(weights.get(k, 0.0)) for k in FACTORS}
    if any(v < 0 or math.isnan(v) for v in w.values()):
        raise ValueError("weights must be non-negative numbers")
    if sum(w.values()) <= 0:
        raise ValueError("at least one weight must be positive")
    return w


def score_one(c: Candidate, weights: dict[str, float], required: list[str], min_completeness: float) -> dict:
    for k, v in c.factors.items():
        if v is not None and not (0.0 <= v <= 1.0):
            raise ValueError(f"factor {k}={v} for {c.facility_id} outside [0,1]")
    total_w = sum(weights.values())
    avail = {k: v for k, v in c.factors.items() if v is not None and weights.get(k, 0) > 0}
    avail_w = sum(weights[k] for k in avail)
    completeness = avail_w / total_w if total_w else 0.0
    missing = [k for k in FACTORS if weights.get(k, 0) > 0 and c.factors.get(k) is None]
    contributions = {k: (weights[k] * v / avail_w if avail_w else 0.0) for k, v in avail.items()}
    withheld_reason = None
    req_missing = [r for r in required if c.factors.get(r) is None]
    if req_missing:
        withheld_reason = f"required factor(s) missing: {req_missing}"
    elif completeness < min_completeness:
        withheld_reason = f"evidence completeness {completeness:.2f} < minimum {min_completeness:.2f}"
    score = None if withheld_reason else sum(contributions.values())
    return {"facility_id": c.facility_id, "name": c.name, "facility_type": c.facility_type,
            "score": score, "status": "withheld" if withheld_reason else "ranked",
            "withheld_reason": withheld_reason, "evidence_completeness": round(completeness, 4),
            "factors": {k: {"value": c.factors.get(k), "weight": weights.get(k, 0),
                            "contribution": contributions.get(k)} for k in FACTORS},
            "missing_factors": missing, "evidence": c.evidence}


def rank(candidates: list[Candidate], weights: dict[str, float], required: list[str],
         min_completeness: float) -> list[dict]:
    w = validate_weights(weights)
    scored = [score_one(c, w, required, min_completeness) for c in candidates]
    ranked = sorted([s for s in scored if s["status"] == "ranked"],
                    key=lambda s: (-s["score"], -s["evidence_completeness"], s["facility_id"]))
    for i, s in enumerate(ranked, start=1):
        s["rank"] = i
        s["explanation"] = explain(s)
    withheld = [s | {"rank": None, "explanation": f"Not ranked: {s['withheld_reason']}."}
                for s in scored if s["status"] == "withheld"]
    return ranked + withheld


def explain(s: dict) -> str:
    parts = []
    for k, f in sorted(s["factors"].items(), key=lambda kv: -(kv[1]["contribution"] or 0)):
        if f["contribution"]:
            parts.append(f"{FACTOR_LABELS[k]} = {f['value']:.2f} (contributes {f['contribution']:.3f})")
    ev = s.get("evidence", {})
    detail = []
    if ev.get("nearest_flood_evidence_m") is not None:
        detail.append(f"nearest flood evidence {ev['nearest_flood_evidence_m']:.0f} m "
                      f"({', '.join(ev.get('evidence_types', []))})")
    if ev.get("access_roads_total") is not None:
        detail.append(f"{ev.get('access_roads_exposed', 0)}/{ev['access_roads_total']} candidate access roads "
                      f"geometrically exposed{'; estimated network isolation' if ev.get('isolated') else ''}")
    if ev.get("peak_percentile") is not None:
        detail.append(f"linked gauge peak at {100 * ev['peak_percentile']:.0f}th percentile of station record")
    miss = ", ".join(s["missing_factors"]) or "none"
    return (f"Rank {s['rank']} score {s['score']:.3f}. " + "; ".join(parts) + ". Evidence: " + "; ".join(detail or ["-"])
            + f". Missing (excluded, not imputed): {miss}. Completeness {s['evidence_completeness']:.0%}.")


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 3:
        return None

    def ranks(x):
        order = sorted(range(len(x)), key=lambda i: x[i])
        r = [0.0] * len(x)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and x[order[j + 1]] == x[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra)); vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return cov / (va * vb) if va and vb else None


def factor_correlations(candidates: list[Candidate], threshold: float) -> tuple[list[dict], list[str]]:
    out, warnings = [], []
    for i, a in enumerate(FACTORS):
        for b in FACTORS[i + 1:]:
            pairs = [(c.factors[a], c.factors[b]) for c in candidates
                     if c.factors.get(a) is not None and c.factors.get(b) is not None]
            rho = spearman([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None
            out.append({"a": a, "b": b, "n": len(pairs), "spearman": rho})
            if rho is not None and abs(rho) >= threshold:
                warnings.append(f"factors {a} and {b} are strongly correlated (rho={rho:.2f}, n={len(pairs)}): "
                                f"possible double counting; consider reducing one weight")
    return out, warnings


def sensitivity(candidates: list[Candidate], weights: dict[str, float], required: list[str], min_c: float,
                perturbation: float, draws: int, top_k: int, seed: int = 42) -> dict:
    base = [s["facility_id"] for s in rank(candidates, weights, required, min_c) if s["status"] == "ranked"]
    if len(base) < 2:
        return {"note": "fewer than 2 ranked facilities: sensitivity not meaningful", "baseline_ranked": len(base)}
    oat = []
    for k in FACTORS:
        if weights.get(k, 0) <= 0:
            continue
        for sign in (-1, 1):
            w2 = dict(weights)
            w2[k] = weights[k] * (1 + sign * perturbation)
            alt = [s["facility_id"] for s in rank(candidates, w2, required, min_c) if s["status"] == "ranked"]
            oat.append({"factor": k, "change": f"{'+' if sign > 0 else '-'}{int(perturbation * 100)}%",
                        "kendall_tau": kendall_tau(base, alt), f"top{top_k}_overlap": top_k_overlap(base, alt, top_k)})
    rng = random.Random(seed)
    positions: dict[str, list[int]] = {f: [] for f in base}
    taus = []
    for _ in range(draws):
        w2 = {k: rng.gammavariate(max(v * 50, 1e-6), 1.0) if v > 0 else 0.0 for k, v in weights.items()}
        alt = [s["facility_id"] for s in rank(candidates, w2, required, min_c) if s["status"] == "ranked"]
        taus.append(kendall_tau(base, alt) or 0.0)
        for i, f in enumerate(alt, start=1):
            if f in positions:
                positions[f].append(i)
    stab = [{"facility_id": f, "baseline_rank": base.index(f) + 1, "min_rank": min(p), "max_rank": max(p),
             "mean_rank": sum(p) / len(p)} for f, p in positions.items() if p]
    return {"one_at_a_time": oat, "monte_carlo": {"draws": draws, "dirichlet_concentration": 50,
                                                  "mean_kendall_tau": sum(taus) / len(taus), "min_kendall_tau": min(taus)},
            "rank_stability": sorted(stab, key=lambda r: r["baseline_rank"])[:200]}
