"""PostgreSQL/PostGIS integration tests on the dedicated TEST database (skipped if unreachable)."""
import pytest
from shapely.geometry import box

pytestmark = pytest.mark.integration


def _counts():
    from backend.database.postgres.repository import counts
    return counts()


def test_schema_indexes_and_constraints(pg_test_db):
    from backend.database.postgres.connection import query
    idx = {r["indexname"] for r in query("SELECT indexname FROM pg_indexes WHERE schemaname='core'")}
    assert {"ix_roads_geom", "ix_fac_geom", "ix_flood_geom"} <= idx
    gist = query("SELECT count(*) n FROM pg_indexes WHERE schemaname='core' AND indexdef ILIKE '%USING gist%'")[0]["n"]
    assert gist >= 5
    assert query("SELECT max(version) v FROM meta.schema_version")[0]["v"] == 2


def test_ingestion_is_idempotent_and_accounts_for_records(pg_test_db):
    from backend.discovery.inventory import discover
    from backend.ingestion.postgres_ingest import ingest_all_postgres
    discover()
    r1 = ingest_all_postgres()
    c1 = _counts()
    r2 = ingest_all_postgres()
    assert c1 == _counts()                            # rerun: no duplicates
    assert c1["roads"] == 40 and c1["facilities"] == 3   # shelter duplicate flagged, not deleted
    f = r1["facilities"]["counts"]
    assert f["input"] == 6 and f["rejected"] == 1 and f["loaded"] == 4 and f["excluded_non_emergency_shelter"] == 1
    assert r1["boundaries"]["status"] == "failed"     # missing dependency reported
    from backend.database.postgres.connection import query
    assert query("SELECT count(*) n FROM integ.integration_errors WHERE error_type='invalid_geometry'")[0]["n"] >= 1
    assert query("SELECT srid FROM geometry_columns WHERE f_table_name='roads'")[0]["srid"] == 4326


def test_spatial_analysis_semantics_and_ranking(pg_test_db):
    from backend.database.postgres.connection import query
    from backend.discovery.inventory import discover
    from backend.geospatial.spatial_analysis import run_spatial_analysis
    from backend.ingestion.postgres_ingest import ingest_all_postgres, upsert_flood_extents
    from backend.ingestion.tracking import RunTracker
    from backend.prioritization.engine import run_ranking
    discover(); ingest_all_postgres()
    t = RunTracker("test", "fixture")
    # polygon covering the synthetic grid column x=-95.38 between y 29.745 and 29.765 and the 'Test General' hospital
    upsert_flood_extents([{"canonical_id": "uf:flood_area:user:t1", "extent_type": "user_supplied", "source_ref": "t",
                           "confidence": 0.8, "derivation": "test", "geom": box(-95.3815, 29.745, -95.3785, 29.765)}], t)
    t.finish()
    r = run_spatial_analysis()
    assert r["status"] == "succeeded", r
    ex = query("SELECT * FROM analytics.road_exposure")
    assert ex and all(e["exposure_class"] == "geometric_exposure" for e in ex)
    for e in ex:                                       # intersect length never exceeds road length
        assert 0 < e["intersect_length_m"] <= e["road_length_m"] + 1e-6
    # vertical segment x=-95.38 from 29.75 to 29.76 lies fully inside: ~1109 m
    full = [e for e in ex if e["intersect_pct"] > 99]
    assert full and all(1000 < e["intersect_length_m"] < 1200 for e in full)
    fe = query("SELECT * FROM analytics.facility_exposure")
    assert any(not e["within_extent"] for e in fe)     # 'Test General' is near, not inside
    acc = query("SELECT status FROM analytics.accessibility")
    assert all(a["status"] == "estimated" for a in acc)
    out = run_ranking(persist=True, with_sensitivity=False)
    assert out["n_candidates"] >= 1
    for res in out["results"]:
        assert res["status"] in ("ranked", "withheld") and res["explanation"]
    assert query("SELECT count(*) n FROM analytics.ranking_runs")[0]["n"] == 1


def test_queries_and_explain(pg_test_db):
    from backend.database.postgres import repository as r
    from backend.discovery.inventory import discover
    from backend.ingestion.postgres_ingest import ingest_all_postgres
    discover(); ingest_all_postgres()
    assert r.roads("E Ave", None, [-95.45, 29.70, -95.30, 29.82], False, 10, 0)["count"] == 10
    near = r.facilities_near(-95.385, 29.755, 500, 10)["rows"]
    assert near and near[0]["distance_m"] < 1
    plan = r.explain("facility_bbox_lookup")["plan"]
    assert plan and "Plan" in plan[0]
