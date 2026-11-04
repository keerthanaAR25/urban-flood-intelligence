"""API contract tests. Run with or without databases: unavailable stores must yield structured 503s."""
import pytest
from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)


def test_root_and_openapi():
    assert client.get("/").status_code == 200
    spec = client.get("/openapi.json").json()
    prefixes = {"/health", "/datasets", "/data-quality", "/pipeline", "/postgres", "/mongo", "/influx", "/neo4j",
                "/integration", "/flood-events", "/water-observations", "/roads", "/facilities", "/population",
                "/flood-extents", "/spatial-analysis", "/impact-analysis", "/priority-ranking", "/benchmarks", "/exports"}
    paths = set(spec["paths"])
    missing = [p for p in prefixes if not any(x == p or x.startswith(p + "/") for x in paths)]
    assert not missing, missing


def test_health_reports_each_database_independently():
    h = client.get("/health").json()
    assert set(h["databases"]) == {"postgres", "mongodb", "influxdb", "neo4j"}
    assert h["overall"] in ("healthy", "degraded", "down")


def test_config_never_exposes_secrets(monkeypatch):
    monkeypatch.setenv("PG_PASSWORD", "super-secret-value")
    from config import settings
    settings.get_settings.cache_clear()
    body = client.get("/system/config").text
    settings.get_settings.cache_clear()
    assert "super-secret-value" not in body


@pytest.mark.parametrize("path", ["/flood-events", "/influx/catalog", "/neo4j/stats"])
def test_unavailable_store_returns_structured_error(path):
    r = client.get(path)
    if r.status_code == 200:
        pytest.skip("store is up")
    assert r.status_code == 503 and {"error", "message", "remediation"} <= set(r.json())


def test_validation_errors():
    assert client.get("/roads", params={"bbox": "1,2,3"}).status_code == 422
    assert client.get("/roads", params={"limit": 999999}).status_code == 422
    assert client.get("/facilities/near", params={"lon": 500, "lat": 0}).status_code == 422
    assert client.post("/pipeline/run", json={"stage": "full_pipeline"}).status_code == 400   # needs confirm
    assert client.post("/pipeline/run", json={"stage": "rm -rf", "confirm": True}).status_code == 422
    assert client.post("/benchmarks/run", json={"scales": [2.0]}).status_code == 422


def test_export_path_traversal_rejected():
    assert client.get("/exports/inventory/..%2F..%2F.env").status_code in (404, 422)
    assert client.get("/exports/secrets/x.csv").status_code == 404
    from backend.api.common import safe_child
    from backend.core.errors import InvalidRequest
    from pathlib import Path
    with pytest.raises(InvalidRequest):
        safe_child(Path("/tmp"), "../etc/passwd")


def test_benchmark_workload_catalogue():
    wl = client.get("/benchmarks/workloads").json()
    assert len(wl) >= 30
