# Database design

## PostgreSQL + PostGIS (`migrations/postgres/001_initial_schema.sql`)

* **Storage SRID:** 4326. Metric work uses `ST_Transform(...,32615)` (UTM 15N) or the `geography` type.
* **Schemas:**

| Schema | Contents |
|---|---|
| `core` | infrastructure + evidence entities |
| `integ` | registry and integration bookkeeping |
| `analytics` | derived relationships and scores |
| `quality` | ingestion quality reports |
| `bench` | benchmark trials + single-database alternative mirrors |
| `meta` | schema version |

* **Integrity:**
  * PKs and natural-key uniqueness, for example `(linearid, segment_no)` and `(source_system, source_id)`.
  * FKs from `analytics.*` to `core.*` with `ON DELETE CASCADE`.
  * `CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom))` on roads, flood extents and boundaries.
  * Enumerated `CHECK`s on `extent_type`, `status`, `entity_type` and `home_database`.
* **Indexes:**
  * GiST on every geometry column (`roads`, `facilities`, `boundaries`, `monitoring_stations`, `flood_extents`,
    `canonical_entities`, `event_locations`).
  * GIN `pg_trgm` index on road names and GIN index on facility properties.
  * B-tree indexes on type and time columns.
  * Expression indexes on the JSONB benchmark mirror.
* **Population geometry is a view** (`core.population_areas`): ACS estimates joined to TIGER boundaries on
  GEOID. Without boundaries, the view is empty and no geometry is invented.
* `analytics.road_exposure.exposure_class = 'geometric_exposure'` makes it explicit that exposure is not
  passability. `analytics.accessibility.status` only allows `estimated` or `not_computed`.

## MongoDB (`backend/database/mongodb/connection.py`)

* **Database:** `flood_events`. **Collection:** `storm_events`.
* **`_id`:** `uf:storm_event:noaa:<EVENT_ID>`, so bulk upserts are idempotent.
* **Validator:** `$jsonSchema` at `validationLevel: moderate`. It requires only identity, `raw` and
  `provenance`; optional NOAA fields can vary freely.
* **Document structure:**
  * Normalized fields: `event_type`, `begin_time_utc`/`end_time_utc` (UTC dates), `damage_property_usd`
    (null = unknown), `location` (GeoJSON Point, only when valid), injuries and deaths.
  * `raw`: the untouched source row.
  * `provenance`: `{source_file, row_number, ...}`.
  * `quality.issues`: data-quality problems found during parsing.
* **Indexes:**
  * Unique on `event_id`.
  * Single or compound on `episode_id`, `(event_type, begin_time_utc)`, `begin_time_utc`, `(state, cz_name)` and
    `damage_property_usd`.
  * `2dsphere` (sparse) on `location`.
  * Text index on `event_narrative` + `episode_narrative`.

## InfluxDB 2.x (`backend/database/influxdb`)

* **Bucket:** `usgs_water`. Retention is set by `INFLUX_RETENTION_DAYS`; 0 means infinite.
* **Measurement:** `water_observation`.
* **Tags** (low cardinality): `site_id`, `parameter_code`, `unit`.
* **Fields:** `value` (float), plus optional `qualifiers` and `approval` (strings).
* **Timestamp:** UTC, second precision.
* **Idempotency:** a point is identified by measurement + tag set + timestamp, so a rewrite overwrites the
  existing point instead of duplicating it.
* **Parameter mapping:** `config/datasets.yaml → usgs.parameters`. Note that `00065` gage height is a water
  height above the gauge datum. It is **not flood depth**.

## Neo4j (`backend/database/neo4j`, `backend/graph/builder.py`)

* **Labels:**
  * `StormEvent` (+`FloodEvent` for flood types)
  * `FloodArea`, `Road`, `PopulationArea`, `Station`
  * `Facility` (+`Hospital` / `Shelter`)
* **Uniqueness:** a uniqueness constraint on `canonical_id` for every label, plus indexes on `facility_type`,
  `extent_type`, `event_type` and `begin_time_utc`.
* **Relationships:**

| Relationship | Source of evidence |
|---|---|
| `ASSOCIATED_WITH` | flood extent linked to an event |
| `INTERSECTS` | `analytics.road_exposure` |
| `AFFECTS` | `analytics.facility_exposure` |
| `PROVIDES_ACCESS_TO` | `analytics.facility_access_roads` |
| `CONNECTS_TO` | road topology, restricted to relevant roads |
| `EXPOSES` | `analytics.population_exposure` |
| `LOCATED_IN` | facility point inside a population area |
| `OBSERVED_AT` | `analytics.event_station_links` |

* **Every relationship carries** `derivation`, `confidence`, `sync_run_id` and `synced_at`.
* **`SERVES` is deliberately not created**, because no service-catchment evidence exists in the sources.
