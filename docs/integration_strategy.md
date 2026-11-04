# Cross-model integration strategy

Orchestrator: `backend/integration/engine.py::run_integration`.

## Steps

1. **`sync_events`** (MongoDB → PostGIS)
   * Reads flood-type event documents.
   * Upserts `integ.event_locations` and registers storm-event canonical IDs (home database = mongodb).
   * For events with valid coordinates, creates `reported_location_buffer` flood evidence: a
     `reported_location_buffer_m` buffer around the begin point, or around the begin–end segment when both
     exist. The buffer is built in UTM 15N and stored with confidence `reported_location_confidence`.
2. **`temporal_alignment`** (MongoDB × InfluxDB, via PostGIS)
   * The window is `[begin − temporal_pre_hours, end + temporal_post_hours]`.
   * Station selection:
     * Stations with coordinates must lie within `spatial_tolerance_m` of the event (geodesic distance).
       These links get `spatial_temporal` confidence.
     * Stations without coordinates are linked at `county_scope_temporal` confidence.
   * Records the peak within the window and its percentile within the station's full loaded record.
3. **`spatial_derivation`** (PostGIS)
   * Computes road exposure, facility exposure, population overlay, candidate access roads and estimated
     accessibility. See `methodology.md`.
4. **`graph_sync`** (PostGIS → Neo4j)
   * Batched `UNWIND … MERGE` operations.
   * Each node and relationship is stamped with `sync_run_id`.
   * Derived relationships not refreshed in the current run are deleted (incremental cleanup, no wipe).
   * The edge list is mirrored to `bench.graph_edges` for SQL comparison.
5. **`reconciliation`**: compares counts across stores and writes `integ.reconciliation`:
   * MongoDB flood events vs PostGIS event mirror
   * InfluxDB sites vs PostGIS station registry
   * PostGIS evidence vs Neo4j relationships
   * stale canonical entities

## Consistency model

Cross-database transactions are not available, so the engine relies on **eventual consistency**:

* Every write is idempotent (deterministic IDs, `ON CONFLICT DO UPDATE`, MongoDB `ReplaceOne(upsert)`,
  InfluxDB point identity, Neo4j `MERGE`). Any step can be re-run.
* Transient errors are retried with exponential backoff (`tenacity`, `integration.retry_attempts`).
* Persistent failures are written to `integ.integration_errors` and to
  `results/quality/<stage>_<source>_latest.json`.
* A failed step does not stop the independent steps after it. The run is then marked `partial`.
* Reconciliation detects partial failures. `integ.sync_status` exposes synchronization lag.
* Run tracking also writes JSON, so a PostgreSQL outage never hides what happened to the other stores.

## Configuration recorded with every run

The following values are stored in `integ.integration_runs.params`: `spatial_tolerance_m`,
`temporal_pre_hours`, `temporal_post_hours`, buffer radius and confidence values (`config/datasets.yaml`).

## Normalization rules

| Concern | Rule |
|---|---|
| CRS | Every vector is reprojected to EPSG:4326 for storage; files without a CRS are rejected, never guessed. Metric work uses EPSG:32615. |
| Time | Everything is UTC. NOAA times come from YEARMONTH/DAY/TIME plus `CZ_TIMEZONE`. USGS RDB times use `tz_cd`. Naive timestamps without a zone are rejected. |
| Facility duplicates | Same type, same normalized name, within 50 m → flagged via `duplicate_of`, never deleted. Unnamed facilities are never merged. |
| Road IDs | A TIGER `LINEARID` repeated on several features becomes numbered segments (`-0`, `-1`, …). |
