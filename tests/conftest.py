"""Shared fixtures. Integration tests switch every store to dedicated *_test databases."""
from __future__ import annotations

import config  # noqa: F401  (clears PostGIS PROJ_LIB before rasterio loads; keep above other imports)

import os
from pathlib import Path

import pytest

from tests.fixtures_factory import make_dataset_tree


@pytest.fixture(scope="session")
def dataset_root(tmp_path_factory) -> Path:
    return make_dataset_tree(tmp_path_factory.mktemp("data"))


@pytest.fixture()
def isolated_settings(monkeypatch, tmp_path, dataset_root):
    """Point DATA_ROOT/RESULTS_ROOT at temp dirs and test databases; reset cached settings/pools."""
    from config import settings as s
    monkeypatch.setenv("DATA_ROOT", str(dataset_root))
    monkeypatch.setenv("RESULTS_ROOT", str(tmp_path / "results"))
    monkeypatch.setenv("PG_DB", os.environ.get("PG_DB_TEST", "flood_intel_test"))
    monkeypatch.setenv("MONGO_DB", os.environ.get("MONGO_DB_TEST", "flood_events_test"))
    monkeypatch.setenv("INFLUX_BUCKET", os.environ.get("INFLUX_BUCKET_TEST", "usgs_water_test"))
    s.get_settings.cache_clear()
    _reset_clients()
    yield s.get_settings()
    s.get_settings.cache_clear()
    _reset_clients()


def _reset_clients():
    from backend.database.postgres import connection as pg
    pg.close()
    import backend.database.mongodb.connection as m
    import backend.database.influxdb.connection as i
    import backend.database.neo4j.connection as n
    m._CLIENT = None
    i._CLIENT = None
    n._DRIVER = None


def _reachable(check) -> bool:
    try:
        return check().get("status") == "up"
    except Exception:
        return False


@pytest.fixture()
def pg_test_db(isolated_settings):
    """Create (if needed) and migrate the PostgreSQL TEST database; skip if the server is unreachable."""
    import psycopg
    s = isolated_settings
    admin = (f"host={s.pg_host} port={s.pg_port} dbname=postgres user={s.pg_user} "
             f"password={s.pg_password.get_secret_value()}")
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (s.pg_db,)).fetchone():
                c.execute(f'CREATE DATABASE "{s.pg_db}"')
    except Exception as exc:
        pytest.skip(f"PostgreSQL not reachable for integration tests: {exc}")
    from backend.database.postgres.connection import apply_migrations, conn
    apply_migrations()
    with conn() as c, c.cursor() as cur:  # clean slate for deterministic assertions
        cur.execute("""TRUNCATE analytics.impact_scores, analytics.ranking_runs, analytics.accessibility,
            analytics.facility_access_roads, analytics.facility_population_area, analytics.population_exposure,
            analytics.facility_exposure, analytics.road_exposure, analytics.event_station_links,
            core.flood_extents, core.facilities, core.roads, core.population_estimates, core.boundaries,
            core.monitoring_stations, integ.canonical_entities, integ.event_locations, integ.source_files,
            integ.integration_errors, integ.integration_runs, quality.reports, bench.results CASCADE""")
        c.commit()
    return s
