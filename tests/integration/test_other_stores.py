"""MongoDB / InfluxDB / Neo4j integration tests (dedicated test db/bucket). Skipped when the server is down."""
import pytest

pytestmark = pytest.mark.integration


def _up(mod):
    try:
        return mod.health().get("status") == "up"
    except Exception:
        return False


def test_mongodb_ingest_idempotent(isolated_settings, dataset_root):
    import backend.database.mongodb.connection as m
    if not _up(m):
        pytest.skip("MongoDB not reachable")
    from backend.discovery.inventory import discover
    from backend.ingestion.mongo_ingest import ingest_storm_events
    from backend.database.mongodb import repository as r
    discover()
    m.events().drop()
    a = ingest_storm_events()
    n1 = r.stats()["total"]
    ingest_storm_events()
    assert n1 == r.stats()["total"] == 3 and a["counts"]["out_of_study_area_skipped"] == 2  # Ohio + HARRISON (TX)
    assert r.search(event_type="Flash Flood")["total"] == 1
    assert r.search(text="downtown")["total"] == 1
    assert "narrative_text" in r.index_info()


def test_influx_ingest_and_query(isolated_settings, dataset_root):
    import backend.database.influxdb.connection as i
    if not _up(i):
        pytest.skip("InfluxDB not reachable")
    from backend.discovery.inventory import discover
    from backend.ingestion.influx_ingest import ingest_observations
    from backend.database.influxdb import repository as r
    discover()
    res = ingest_observations(also_mirror_to_postgres=False)
    assert res["counts"]["loaded"] == 95 and res["counts"]["rejected"] == 1
    s = r.series(["08074000"], "00065", None, None)
    assert s["count"] == 47
    assert r.series(["08074000"], "00065", None, None, window="1d", fn="max")["count"] >= 2


def test_neo4j_health_and_constraints(isolated_settings):
    import backend.database.neo4j.connection as n
    if not _up(n):
        pytest.skip("Neo4j not reachable")
    assert n.initialize()["constraints"] == 6
