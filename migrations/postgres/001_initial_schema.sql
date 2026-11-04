-- Urban Flood Intelligence: PostgreSQL + PostGIS schema (structured + spatial integration hub).
-- Idempotent: safe to run repeatedly. Storage SRID 4326; metric work uses ST_Transform(...,32615) or geography.
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE SCHEMA IF NOT EXISTS meta;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS integ;
CREATE SCHEMA IF NOT EXISTS analytics;
CREATE SCHEMA IF NOT EXISTS quality;
CREATE SCHEMA IF NOT EXISTS bench;

CREATE TABLE IF NOT EXISTS meta.schema_version (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- provenance
CREATE TABLE IF NOT EXISTS integ.source_files (
    source_file_id  BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,          -- e.g. tiger_roads, osm_facilities
    rel_path        TEXT NOT NULL,
    sha256          TEXT,
    size_bytes      BIGINT,
    first_loaded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_loaded_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, rel_path)
);

-- ---------------------------------------------------------------- canonical registry
CREATE TABLE IF NOT EXISTS integ.canonical_entities (
    canonical_id   TEXT PRIMARY KEY,
    entity_type    TEXT NOT NULL CHECK (entity_type IN ('road','facility','population_area','station','storm_event','flood_area','boundary')),
    source_system  TEXT NOT NULL,
    source_id      TEXT NOT NULL,
    home_database  TEXT NOT NULL CHECK (home_database IN ('postgres','mongodb','influxdb','neo4j')),
    geom           geometry(Geometry, 4326),
    attrs_hash     TEXT,
    first_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_id, entity_type)
);
CREATE INDEX IF NOT EXISTS ix_canon_type ON integ.canonical_entities (entity_type);
CREATE INDEX IF NOT EXISTS ix_canon_geom ON integ.canonical_entities USING GIST (geom);

-- ---------------------------------------------------------------- infrastructure
CREATE TABLE IF NOT EXISTS core.roads (
    road_id        BIGSERIAL PRIMARY KEY,
    canonical_id   TEXT NOT NULL UNIQUE,
    linearid       TEXT NOT NULL,
    segment_no     INTEGER NOT NULL DEFAULT 0,          -- TIGER LINEARID can repeat; disambiguated per feature
    fullname       TEXT,
    rttyp          TEXT,
    mtfcc          TEXT,
    geom           geometry(MultiLineString, 4326) NOT NULL,
    length_m       DOUBLE PRECISION,
    source_file_id BIGINT REFERENCES integ.source_files(source_file_id),
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (linearid, segment_no),
    CONSTRAINT roads_geom_valid CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom))
);
CREATE INDEX IF NOT EXISTS ix_roads_geom ON core.roads USING GIST (geom);
CREATE INDEX IF NOT EXISTS ix_roads_mtfcc ON core.roads (mtfcc);
CREATE INDEX IF NOT EXISTS ix_roads_name_trgm ON core.roads USING GIN (fullname gin_trgm_ops);

CREATE TABLE IF NOT EXISTS core.facilities (
    facility_id    BIGSERIAL PRIMARY KEY,
    canonical_id   TEXT NOT NULL UNIQUE,
    source_system  TEXT NOT NULL,                       -- osm
    source_id      TEXT NOT NULL,                       -- e.g. node/123, way/456
    facility_type  TEXT NOT NULL,                       -- hospital | shelter | clinic | ...
    name           TEXT,
    capacity       INTEGER,                             -- only when a source attribute exists (e.g. OSM beds)
    operational_status TEXT,
    properties     JSONB NOT NULL DEFAULT '{}'::jsonb,  -- original source properties preserved
    geom           geometry(Point, 4326) NOT NULL,      -- representative point
    footprint      geometry(Geometry, 4326),            -- original polygon if the source was an area
    source_file_id BIGINT REFERENCES integ.source_files(source_file_id),
    duplicate_of   TEXT REFERENCES core.facilities(canonical_id) DEFERRABLE INITIALLY DEFERRED,
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_id)
);
CREATE INDEX IF NOT EXISTS ix_fac_geom ON core.facilities USING GIST (geom);
CREATE INDEX IF NOT EXISTS ix_fac_type ON core.facilities (facility_type);
CREATE INDEX IF NOT EXISTS ix_fac_props ON core.facilities USING GIN (properties);

CREATE TABLE IF NOT EXISTS core.population_estimates (
    geo_id          TEXT PRIMARY KEY,                    -- Census GEO_ID e.g. 1400000US48201xxxxxx
    geoid           TEXT NOT NULL,                       -- short GEOID joinable to TIGER
    summary_level   TEXT NOT NULL,                       -- 050 county, 140 tract, 150 block group
    name            TEXT,
    total_population INTEGER,                            -- NULL when suppressed / annotated
    moe             INTEGER,
    estimate_annotation TEXT,                            -- Census special code if any
    moe_annotation  TEXT,
    acs_table       TEXT NOT NULL DEFAULT 'B01003',
    acs_vintage     TEXT,
    source_file_id  BIGINT REFERENCES integ.source_files(source_file_id),
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_pop_geoid ON core.population_estimates (geoid);

CREATE TABLE IF NOT EXISTS core.boundaries (
    geoid          TEXT PRIMARY KEY,
    boundary_type  TEXT NOT NULL,                        -- county | tract | blockgroup
    name           TEXT,
    aland_m2       DOUBLE PRECISION,
    awater_m2      DOUBLE PRECISION,
    geom           geometry(MultiPolygon, 4326) NOT NULL,
    source_file_id BIGINT REFERENCES integ.source_files(source_file_id),
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT boundaries_geom_valid CHECK (ST_IsValid(geom))
);
CREATE INDEX IF NOT EXISTS ix_bnd_geom ON core.boundaries USING GIST (geom);

-- Population areas = estimates joined to geometries (a view: never fabricated geometry).
CREATE OR REPLACE VIEW core.population_areas AS
SELECT p.geo_id, p.geoid, p.summary_level, p.name, p.total_population, p.moe,
       b.boundary_type, b.geom, b.aland_m2,
       'uf:population_area:census:' || p.geoid AS canonical_id
FROM core.population_estimates p
JOIN core.boundaries b ON b.geoid = p.geoid;

CREATE TABLE IF NOT EXISTS core.monitoring_stations (
    site_id        TEXT PRIMARY KEY,                     -- USGS site number, e.g. 08074000
    canonical_id   TEXT NOT NULL UNIQUE,
    name           TEXT,
    agency         TEXT DEFAULT 'USGS',
    geom           geometry(Point, 4326),                -- NULL if coordinates unknown (never invented)
    parameters     TEXT[] NOT NULL DEFAULT '{}',
    metadata       JSONB NOT NULL DEFAULT '{}'::jsonb,
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_sta_geom ON core.monitoring_stations USING GIST (geom);

-- Flood evidence geometries. extent_type distinguishes mapped inundation from weaker evidence.
CREATE TABLE IF NOT EXISTS core.flood_extents (
    flood_area_id  BIGSERIAL PRIMARY KEY,
    canonical_id   TEXT NOT NULL UNIQUE,
    extent_type    TEXT NOT NULL CHECK (extent_type IN ('sar_derived','reported_location_buffer','user_supplied')),
    event_canonical_id TEXT,                             -- linked storm event if any
    source_ref     TEXT NOT NULL,                        -- chip id / NOAA event id / file name
    confidence     DOUBLE PRECISION NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    derivation     TEXT NOT NULL,                        -- documented rule that produced the geometry
    valid_from     TIMESTAMPTZ,
    valid_to       TIMESTAMPTZ,
    in_study_area  BOOLEAN NOT NULL DEFAULT FALSE,
    area_m2        DOUBLE PRECISION,
    geom           geometry(MultiPolygon, 4326) NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT flood_geom_valid CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom))
);
CREATE INDEX IF NOT EXISTS ix_flood_geom ON core.flood_extents USING GIST (geom);
CREATE INDEX IF NOT EXISTS ix_flood_event ON core.flood_extents (event_canonical_id);

-- Storm-event locations mirrored from MongoDB for spatial matching (MongoDB remains the event store).
CREATE TABLE IF NOT EXISTS integ.event_locations (
    event_canonical_id TEXT PRIMARY KEY,
    noaa_event_id  TEXT NOT NULL,
    event_type     TEXT,
    begin_time_utc TIMESTAMPTZ,
    end_time_utc   TIMESTAMPTZ,
    begin_geom     geometry(Point, 4326),
    end_geom       geometry(Point, 4326),
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_evloc_geom ON integ.event_locations USING GIST (begin_geom);
CREATE INDEX IF NOT EXISTS ix_evloc_time ON integ.event_locations (begin_time_utc);

-- ---------------------------------------------------------------- integration bookkeeping
CREATE TABLE IF NOT EXISTS integ.integration_runs (
    run_id        TEXT PRIMARY KEY,
    stage         TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('running','succeeded','partial','failed')),
    run_mode      TEXT NOT NULL,
    params        JSONB NOT NULL DEFAULT '{}'::jsonb,
    counts        JSONB NOT NULL DEFAULT '{}'::jsonb,   -- input/accepted/rejected/duplicate/loaded
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    duration_s    DOUBLE PRECISION,
    message       TEXT
);
CREATE TABLE IF NOT EXISTS integ.integration_errors (
    error_id      BIGSERIAL PRIMARY KEY,
    run_id        TEXT,
    stage         TEXT NOT NULL,
    source        TEXT,
    record_ref    TEXT,
    error_type    TEXT NOT NULL,
    message       TEXT NOT NULL,
    payload       JSONB,
    attempts      INTEGER NOT NULL DEFAULT 1,
    resolved      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_interr_run ON integ.integration_errors (run_id);
CREATE TABLE IF NOT EXISTS integ.sync_status (
    source        TEXT NOT NULL,
    destination   TEXT NOT NULL,
    entity_type   TEXT NOT NULL,
    last_synced_at TIMESTAMPTZ,
    source_count  BIGINT,
    dest_count    BIGINT,
    last_run_id   TEXT,
    PRIMARY KEY (source, destination, entity_type)
);
CREATE TABLE IF NOT EXISTS integ.reconciliation (
    recon_id      BIGSERIAL PRIMARY KEY,
    run_id        TEXT,
    check_name    TEXT NOT NULL,
    expected      BIGINT,
    observed      BIGINT,
    discrepancy   BIGINT,
    sample_missing JSONB,
    checked_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- derived spatial relationships
CREATE TABLE IF NOT EXISTS analytics.road_exposure (
    road_canonical_id  TEXT NOT NULL REFERENCES core.roads(canonical_id) ON DELETE CASCADE,
    flood_canonical_id TEXT NOT NULL REFERENCES core.flood_extents(canonical_id) ON DELETE CASCADE,
    intersect_length_m DOUBLE PRECISION NOT NULL,
    road_length_m      DOUBLE PRECISION NOT NULL,
    intersect_pct      DOUBLE PRECISION NOT NULL,
    exposure_class     TEXT NOT NULL DEFAULT 'geometric_exposure',   -- NOT passability
    confidence         DOUBLE PRECISION NOT NULL,
    derivation         TEXT NOT NULL,
    computed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (road_canonical_id, flood_canonical_id)
);
CREATE TABLE IF NOT EXISTS analytics.facility_exposure (
    facility_canonical_id TEXT NOT NULL REFERENCES core.facilities(canonical_id) ON DELETE CASCADE,
    flood_canonical_id    TEXT NOT NULL REFERENCES core.flood_extents(canonical_id) ON DELETE CASCADE,
    distance_m            DOUBLE PRECISION NOT NULL,
    within_extent         BOOLEAN NOT NULL,
    confidence            DOUBLE PRECISION NOT NULL,
    derivation            TEXT NOT NULL,
    computed_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (facility_canonical_id, flood_canonical_id)
);
CREATE TABLE IF NOT EXISTS analytics.population_exposure (
    geoid               TEXT NOT NULL,
    flood_canonical_id  TEXT NOT NULL REFERENCES core.flood_extents(canonical_id) ON DELETE CASCADE,
    overlap_area_m2     DOUBLE PRECISION NOT NULL,
    area_fraction       DOUBLE PRECISION NOT NULL,
    estimated_exposed_population DOUBLE PRECISION,       -- area-weighted; uniform-density assumption
    method              TEXT NOT NULL,
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (geoid, flood_canonical_id)
);
CREATE TABLE IF NOT EXISTS analytics.facility_access_roads (
    facility_canonical_id TEXT NOT NULL REFERENCES core.facilities(canonical_id) ON DELETE CASCADE,
    road_canonical_id     TEXT NOT NULL REFERENCES core.roads(canonical_id) ON DELETE CASCADE,
    distance_m            DOUBLE PRECISION NOT NULL,
    confidence            DOUBLE PRECISION NOT NULL,
    derivation            TEXT NOT NULL,
    PRIMARY KEY (facility_canonical_id, road_canonical_id)
);
CREATE TABLE IF NOT EXISTS analytics.facility_population_area (
    facility_canonical_id TEXT NOT NULL REFERENCES core.facilities(canonical_id) ON DELETE CASCADE,
    geoid                 TEXT NOT NULL,
    relation              TEXT NOT NULL DEFAULT 'located_in',   -- containment, NOT service catchment
    PRIMARY KEY (facility_canonical_id, geoid)
);
CREATE TABLE IF NOT EXISTS analytics.event_station_links (
    event_canonical_id   TEXT NOT NULL,
    station_canonical_id TEXT NOT NULL,
    match_method         TEXT NOT NULL,          -- spatial_temporal | county_scope_temporal
    distance_m           DOUBLE PRECISION,
    window_start         TIMESTAMPTZ NOT NULL,
    window_end           TIMESTAMPTZ NOT NULL,
    peak_value           DOUBLE PRECISION,
    peak_parameter       TEXT,
    peak_percentile      DOUBLE PRECISION,       -- vs. the station's full loaded record
    n_observations       INTEGER,
    confidence           DOUBLE PRECISION NOT NULL,
    computed_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (event_canonical_id, station_canonical_id, peak_parameter)
);
CREATE TABLE IF NOT EXISTS analytics.accessibility (
    facility_canonical_id TEXT NOT NULL REFERENCES core.facilities(canonical_id) ON DELETE CASCADE,
    scenario              TEXT NOT NULL,
    access_roads_total    INTEGER NOT NULL,
    access_roads_exposed  INTEGER NOT NULL,
    exposed_fraction      DOUBLE PRECISION,
    isolated_from_main_network BOOLEAN,
    status                TEXT NOT NULL CHECK (status IN ('estimated','not_computed')),
    method                TEXT NOT NULL,
    computed_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (facility_canonical_id, scenario)
);
CREATE TABLE IF NOT EXISTS analytics.ranking_runs (
    ranking_run_id  TEXT PRIMARY KEY,
    config_version  TEXT NOT NULL,
    weights         JSONB NOT NULL,
    params          JSONB NOT NULL,
    run_mode        TEXT NOT NULL,
    n_candidates    INTEGER, n_ranked INTEGER, n_withheld INTEGER,
    warnings        JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS analytics.impact_scores (
    ranking_run_id        TEXT NOT NULL REFERENCES analytics.ranking_runs(ranking_run_id) ON DELETE CASCADE,
    facility_canonical_id TEXT NOT NULL,
    rank                  INTEGER,
    score                 DOUBLE PRECISION,
    status                TEXT NOT NULL CHECK (status IN ('ranked','withheld')),
    evidence_completeness DOUBLE PRECISION NOT NULL,
    factors               JSONB NOT NULL,          -- raw + normalized values + contributions
    explanation           TEXT NOT NULL,
    PRIMARY KEY (ranking_run_id, facility_canonical_id)
);

-- ---------------------------------------------------------------- data quality & benchmarks
CREATE TABLE IF NOT EXISTS quality.reports (
    report_id   BIGSERIAL PRIMARY KEY,
    source      TEXT NOT NULL,
    run_id      TEXT,
    counts      JSONB NOT NULL,     -- input, accepted, rejected, duplicated, transformed, loaded
    issues      JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS bench.results (
    trial_id     BIGSERIAL PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    workload     TEXT NOT NULL,
    database     TEXT NOT NULL,
    scale        DOUBLE PRECISION NOT NULL,
    trial_no     INTEGER NOT NULL,
    is_warmup    BOOLEAN NOT NULL,
    latency_ms   DOUBLE PRECISION,
    rows_returned BIGINT,
    succeeded    BOOLEAN NOT NULL,
    error        TEXT,
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_bench_exp ON bench.results (experiment_id);
-- Single-database alternatives (PPT slide 20): mirrors used ONLY for comparative benchmarking.
CREATE TABLE IF NOT EXISTS bench.water_observations (
    site_id TEXT NOT NULL, parameter_code TEXT NOT NULL, ts TIMESTAMPTZ NOT NULL, value DOUBLE PRECISION,
    PRIMARY KEY (site_id, parameter_code, ts)
);
CREATE TABLE IF NOT EXISTS bench.storm_event_docs (
    doc_id TEXT PRIMARY KEY, doc JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_bench_docs_type ON bench.storm_event_docs ((doc->>'event_type'));
CREATE INDEX IF NOT EXISTS ix_bench_docs_time ON bench.storm_event_docs (((doc->>'begin_time_utc')));
CREATE TABLE IF NOT EXISTS bench.graph_edges (
    src TEXT NOT NULL, dst TEXT NOT NULL, rel TEXT NOT NULL, PRIMARY KEY (src, dst, rel)
);
CREATE INDEX IF NOT EXISTS ix_bench_edges_dst ON bench.graph_edges (dst);

INSERT INTO meta.schema_version (version, description) VALUES (1, 'initial polyglot hub schema')
ON CONFLICT (version) DO NOTHING;
