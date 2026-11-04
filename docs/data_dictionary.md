# Data dictionary

## Canonical identifiers

Format: `uf:<entity_type>:<source_system>:<source_id>`. The ID is deterministic: the same source record always
produces the same ID.

| Entity | Example | Home store |
|---|---|---|
| road | `uf:road:tiger:1104475123456-0` (LINEARID-segment) | postgres |
| facility | `uf:facility:osm:node/123456` | postgres |
| population_area | `uf:population_area:census:48201xxxxxx` | postgres |
| station | `uf:station:usgs:08074000` | influxdb |
| storm_event | `uf:storm_event:noaa:1234567` | mongodb |
| flood_area | `uf:flood_area:sen1floods11:USA_123`, `uf:flood_area:noaa:1234567-buffer`, `uf:flood_area:user:<file>-<i>` | postgres |

## PostgreSQL tables

### `core`

| Table | Key columns |
|---|---|
| `roads` | canonical_id, linearid, segment_no, fullname, rttyp, mtfcc, geom (MultiLineString 4326), length_m (UTM 15N), source_file_id |
| `facilities` | canonical_id, source_id (OSM type/id), facility_type, name, capacity (only from OSM `beds`/`capacity`), properties (original JSONB), geom (Point), footprint (original polygon), duplicate_of |
| `population_estimates` | geo_id (Census GEO_ID), geoid, summary_level (050/140/150), total_population (NULL if annotated), moe, estimate_annotation, acs_vintage |
| `boundaries` | geoid, boundary_type, name, aland_m2, awater_m2, geom (MultiPolygon) |
| `monitoring_stations` | site_id, canonical_id, name, geom (NULL if unknown), parameters[], metadata |
| `flood_extents` | canonical_id, extent_type ∈ {sar_derived, reported_location_buffer, user_supplied}, event_canonical_id, source_ref, confidence, derivation, valid_from/to, in_study_area, area_m2, geom |

### `integ`

| Table | Purpose |
|---|---|
| `canonical_entities` | registry of every canonical ID, its home database and source |
| `source_files` | provenance: source, rel_path, sha256, size, load times |
| `event_locations` | MongoDB event location/time mirror for spatial matching |
| `integration_runs` | per-stage run record, including the counts listed below |
| `integration_errors` | dead letters: record_ref, error_type, message, payload |
| `sync_status` | source → destination freshness and counts |
| `reconciliation` | cross-store count checks |

`integration_runs.counts` holds: input, accepted, rejected, duplicated, transformed, loaded, failed.

### `analytics`

| Table | Meaning |
|---|---|
| `road_exposure` | intersect_length_m, intersect_pct, `exposure_class=geometric_exposure`, confidence, derivation |
| `facility_exposure` | distance_m, within_extent, confidence |
| `population_exposure` | overlap_area_m2, area_fraction, estimated_exposed_population (uniform-density estimate) |
| `facility_access_roads` | roads within `access_road_radius_m`; candidate access, not verified |
| `facility_population_area` | containment (`located_in`); this is **not** a service area |
| `event_station_links` | match_method, distance_m, window, peak_value, peak_parameter, peak_percentile, confidence |
| `accessibility` | access_roads_total/exposed, exposed_fraction, isolated_from_main_network, status=`estimated` |
| `ranking_runs` | one row per ranking run: audit record of weights, params, counts, warnings |
| `impact_scores` | rank, score, status ∈ {ranked, withheld}, evidence_completeness, factors JSONB, explanation |

### `bench` and `quality`

* `bench.results`: per-trial benchmark rows.
* `bench.water_observations`, `bench.storm_event_docs`, `bench.graph_edges`: mirrors used **only** for
  comparison benchmarks.
* `quality.reports`: per-run counts and issues.

## MongoDB `storm_events` document

* **Identity and classification:** `_id`, event_id, episode_id, event_type, state, state_fips, cz_type, cz_fips,
  cz_name, wfo, source, flood_cause.
* **Time:** begin_time_utc, end_time_utc, timezone_code.
* **Impacts:** injuries{direct, indirect}, deaths{direct, indirect}, damage_property_usd, damage_crops_usd,
  magnitude.
* **Narratives:** episode_narrative, event_narrative.
* **Geometry:** location / end_location (GeoJSON).
* **Lineage:** raw{original columns}, provenance{source_file, row_number, source_system, ingested_at},
  quality{issues[]}.

## InfluxDB

Measurement `water_observation`:

* **Tags:** site_id, parameter_code, unit
* **Fields:** value, qualifiers, approval
* **Time:** UTC

## Neo4j

Nodes carry the PostGIS attributes listed above. Relationships carry derivation, confidence and sync metadata
(see `database_design.md`).

## Scoring factors (`config/scoring.yaml`)

| Factor | Definition | Missing when |
|---|---|---|
| flood_exposure | max over evidence of `confidence × (1 if inside else max(0, 1 − d/buffer))` | never for candidates (required) |
| environmental_severity | max empirical percentile of the linked gauge peak (00065/00060) | no event–station link |
| access_impact | 1.0 if estimated isolated, else exposed_fraction of candidate access roads | no road within the radius |
| criticality | configured per facility type | never |
| population_context | min-max-normalized population of the containing tract/block group | no boundary geometry |
| graph_dependency | min-max-normalized count of distinct flood areas reaching the facility in Neo4j | Neo4j unavailable |
