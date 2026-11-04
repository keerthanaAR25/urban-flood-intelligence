import pytest

from backend.prioritization.scoring import Candidate, factor_correlations, rank, sensitivity, validate_weights
from backend.utils.stats import kendall_tau, minmax, summarize, top_k_overlap

W = {"flood_exposure": 0.3, "environmental_severity": 0.15, "access_impact": 0.2, "criticality": 0.15,
     "population_context": 0.1, "graph_dependency": 0.1}


def C(i, **f):
    base = {k: None for k in W}
    base.update(f)
    return Candidate(f"f{i}", f"F{i}", "hospital", base)


def test_renormalizes_over_available_factors_and_reports_completeness():
    r = rank([C(1, flood_exposure=1.0, access_impact=0.5, criticality=1.0)], W, ["flood_exposure"], 0.5)[0]
    assert r["status"] == "ranked"
    assert r["evidence_completeness"] == pytest.approx(0.65)
    assert r["score"] == pytest.approx((0.3 * 1 + 0.2 * 0.5 + 0.15 * 1) / 0.65)
    assert set(r["missing_factors"]) == {"environmental_severity", "population_context", "graph_dependency"}
    assert sum(f["contribution"] or 0 for f in r["factors"].values()) == pytest.approx(r["score"])


def test_withholds_without_required_factor_or_minimum_evidence():
    out = rank([C(1, criticality=1.0, access_impact=1.0), C(2, flood_exposure=0.9)], W, ["flood_exposure"], 0.5)
    by = {r["facility_id"]: r for r in out}
    assert by["f1"]["status"] == "withheld" and "required" in by["f1"]["withheld_reason"]
    assert by["f2"]["status"] == "withheld" and "completeness" in by["f2"]["withheld_reason"]
    assert by["f1"]["score"] is None


def test_missing_is_not_treated_as_zero():
    a = rank([C(1, flood_exposure=0.8, criticality=0.5, access_impact=0.5)], W, [], 0.0)[0]["score"]
    b = rank([C(1, flood_exposure=0.8, criticality=0.5, access_impact=0.5, environmental_severity=0.0)], W, [], 0.0)[0]["score"]
    assert a > b     # an observed 0 lowers the score; a missing value does not


def test_ordering_and_explanations():
    out = rank([C(1, flood_exposure=0.2, criticality=1, access_impact=0.1),
                C(2, flood_exposure=0.9, criticality=1, access_impact=0.9)], W, ["flood_exposure"], 0.5)
    assert [r["facility_id"] for r in out] == ["f2", "f1"] and out[0]["rank"] == 1
    assert "Missing (excluded, not imputed)" in out[0]["explanation"]


def test_input_validation():
    with pytest.raises(ValueError):
        validate_weights({"nonsense": 1})
    with pytest.raises(ValueError):
        validate_weights({"flood_exposure": -1})
    with pytest.raises(ValueError):
        validate_weights({k: 0 for k in W})
    with pytest.raises(ValueError):
        rank([C(1, flood_exposure=1.5)], W, [], 0)


def test_sensitivity_and_correlation():
    cands = [C(i, flood_exposure=i / 10, criticality=1.0, access_impact=(10 - i) / 10) for i in range(1, 9)]
    s = sensitivity(cands, W, ["flood_exposure"], 0.5, 0.2, 30, 3)
    assert s["one_at_a_time"] and -1 <= s["monte_carlo"]["mean_kendall_tau"] <= 1
    corr, warn = factor_correlations(cands, 0.8)
    assert any("flood_exposure and access_impact" in w for w in warn)


def test_stats_helpers():
    s = summarize([1, 2, 3, 4])
    assert s["median"] == 2.5 and s["p90"] is None   # too few trials for p90
    assert summarize([])["n"] == 0
    assert minmax([1, None, 3]) == [0.0, None, 1.0]
    assert kendall_tau(["a", "b", "c"], ["a", "b", "c"]) == 1.0
    assert kendall_tau(["a", "b", "c"], ["c", "b", "a"]) == -1.0
    assert top_k_overlap(["a", "b"], ["b", "c"], 2) == 0.5
