# Requirements traceability matrix

## Status legend

| Status | Meaning |
|---|---|
| **V-EXEC** | Verified by execution in the build environment: real PostgreSQL 16 + PostGIS 3, synthetic fixtures that mimic the real formats |
| **V-UNIT** | Implemented; logic verified by unit tests; not executed against a live server |
| **IMPL** | Implemented; not executed in the build environment (requires a live MongoDB, InfluxDB or Neo4j) |
| **LIMIT** | Not fulfilled because data or methods are missing; the gap is reported by the system |
| **NOT IMPL** | Not implemented in this delivery |

None of the statuses below rests on results from your real datasets. They have not been run yet.

| ID | Slide | Requirement | Module | DB | API / UI | Test / check | Status |
|---|---|---|---|---|---|---|---|
| R01 | 2 | Manage heterogeneous flood data across workloads | whole system | all | Overview | `validate_system.py` | V-EXEC (PG) / IMPL (others) |
| R02 | 3–4 | Evidence-based prioritization, not autonomous control | `prioritization/*`, UI disclaimers | PG | p9 | `test_scoring.py` | V-UNIT + V-EXEC |
| R03 | 11, 14 O1 | Characterize structural/temporal/spatial/relational data | `discovery/*` | — | `/datasets`, p2 | `test_discovery.py` | V-EXEC |
| R04 | 13, 15 O2 | Map workload → requirement → model | `docs/architecture.md`, store modules | all | p1 | design review | IMPL |
| R05 | 14 O3 | Ingestion pipelines per source | `ingestion/*` | all | `/pipeline`, p12 | `test_parsers.py`, `test_postgres_pipeline.py`, `test_other_stores.py` | V-EXEC (PG), V-UNIT (NOAA/USGS parsing), IMPL (Mongo/Influx writes) |
| R06 | 16 | Relational integrity: PK/FK/constraints | `001_initial_schema.sql` | PG | `/postgres/indexes` | `test_schema_indexes_and_constraints` | V-EXEC |
| R07 | 16 | Joins and aggregation | `postgres/repository.py` | PG | `/spatial-analysis/facilities-by-area` | `test_queries_and_explain` | V-EXEC |
| R08 | 16 | ST_Intersects/Within/DWithin/Distance/Intersection, GiST | `geospatial/spatial_analysis.py` | PG | `/spatial-analysis/*`, p3 | `test_spatial_analysis_semantics_and_ranking` | V-EXEC |
| R09 | 16 | Road intersection length and percentage | `compute_road_exposure` | PG | `/spatial-analysis/road-intersections` | asserts ≈1109 m segment, ≤ road length | V-EXEC |
| R10 | 16 | Population-area overlap | `compute_population_exposure` | PG | `/spatial-analysis/population-overlap` | — | IMPL (code path skipped: no tract geometry in fixtures or in your current ACS file) — LIMIT |
| R11 | 16 | EXPLAIN ANALYZE plans | `repository.explain` | PG | `/postgres/explain/*`, p3 | `test_queries_and_explain` | V-EXEC |
| R12 | 16 | Invalid/empty geometry handling | `clean_geometry`, CHECK constraints | PG | dead letters | `test_geometry_cleaning`, rejection asserted | V-EXEC |
| R13 | 17 | Flexible event documents, validator, raw preserved | `noaa_parser.py`, `mongodb/connection.py` | Mongo | `/flood-events`, p4 | `test_noaa_document_preserves_raw…` | V-UNIT (parser); IMPL (Mongo) |
| R14 | 17 | Mongo indexes, text search, aggregations, quality report | `mongodb/repository.py` | Mongo | `/mongo/*`, p4 | `test_mongodb_ingest_idempotent` (skipped: no server) | IMPL |
| R15 | 17 | InfluxDB bucket, tags/fields, time-window queries, aggregation, percentiles, gaps | `influxdb/*` | Influx | `/water-observations*`, p5 | `test_influx_ingest_and_query` (skipped) | IMPL |
| R16 | 17 | USGS parsing: RDB/OGC/WaterML, UTC, missing stays missing | `usgs_parser.py` | — | — | `test_usgs_rdb_parsing…`, `test_usgs_ogc_csv` | V-UNIT |
| R17 | 18 | Neo4j constraints, MERGE, provenance, multi-hop | `graph/*`, `neo4j/*` | Neo4j | `/neo4j/*`, p6 | `test_neo4j_health_and_constraints` (skipped) | IMPL |
| R18 | 18 | Graph consistency vs PostgreSQL | `queries.consistency_check`, `engine.reconcile` | PG+Neo4j | `/neo4j/consistency`, p11 | — | IMPL |
| R19 | 18 | No fictional edges; SERVES only with evidence | `graph/builder.py` | Neo4j | p6 info banner | design: SERVES never created | IMPL |
| R20 | 19–20 | Comparative suitability; single-DB alternatives benchmarked | `benchmarking/workloads.py` | all | `/benchmarks/*`, p10 | `test_benchmark_logic.py` | V-UNIT; experiments not executed on real data |
| R21 | 21–22 | Stage 1: sources (USGS, NOAA, Sen1Floods11, TIGER, ACS, OSM) from local files | `discovery`, `ingestion` | — | p2 | `test_discovery.py` | V-EXEC (format handling) |
| R22 | 21 | Live external API fetch (USGS IV, Overpass, ACS API) | config placeholder only | — | — | — | **NOT IMPL** (local cached files only; `ENABLE_EXTERNAL_APIS` unused) |
| R23 | 21–22 | Stage 2: ML/DL flood-extent extraction | `satellite/sen1floods11.py` | PG | `/flood-extents`, p3 | `test_satellite.py` + pipeline run on fixtures | V-EXEC (fixtures) — LIMIT on your data (labels likely missing; outside Harris) |
| R24 | 22 | Stage 3: canonical IDs | `utils/ids.py`, `integ.canonical_entities` | PG | `/integration/canonical`, p11 | `test_canonical_ids…` | V-EXEC |
| R25 | 22 | Spatial matching | `engine.sync_events`, `align_events_with_observations` | PG/Mongo/Influx | p11 | — | IMPL |
| R26 | 22 | Temporal alignment | `engine.align_events_with_observations` | Mongo×Influx | p8 | — | IMPL |
| R27 | 22 | Derived relationships with confidence/derivation | `spatial_analysis.py`, `builder.py` | PG/Neo4j | p8, p6 | spatial test | V-EXEC (PG side) |
| R28 | Part 5 | Retries, dead letters, partial-failure continuation, reconciliation | `engine.py`, `tracking.py` | all | `/integration/*`, p11 | partial-failure run observed in the build session (3 stores down → `partial`) | V-EXEC |
| R29 | 22 | Stage 5: impact analysis | `routes_analysis.impact_*` | PG | `/impact-analysis/*`, p8 | API test | V-EXEC |
| R30 | 14 O6 | Explainable ranking, missing-data policy, withholding | `scoring.py`, `engine.py` | PG | `/priority-ranking/*`, p9 | `test_scoring.py` (7 tests) | V-UNIT + V-EXEC |
| R31 | O6 | Sensitivity and stability analysis | `scoring.sensitivity` | — | p9 | `test_sensitivity_and_correlation` | V-UNIT |
| R32 | O6 | Audit trail and CSV export | `analytics.ranking_runs`, `results/rankings` | PG | p9 | spatial test asserts persisted run | V-EXEC |
| R33 | 22 | Stage 7: decision-support dashboard (12 pages) | `frontend/*` | — | all pages | `tests/dashboard` 13/13 | V-EXEC (page load only; Mongo/Influx/Neo4j views shown in error state) |
| R34 | 23 | Evaluation: ingestion, latency, temporal, spatial, traversal, scalability, integration overhead | `benchmarking/*` | all | p10 | logic tests | IMPL; **no benchmark executed on real data** |
| R35 | 24 | Harris County study area, coverage screening | `classifier.coverage_status`, `in_study_area` | PG | p2, p7 | `test_discovery_reports…` | V-EXEC |
| R36 | 24 | Limitations disclosed | `docs/limitations.md`, UI warnings | — | all pages | — | Done |
| R37 | Part 8 | FastAPI route groups, validation, structured errors, path-traversal protection | `backend/api/*` | — | `/docs` | `tests/api` (8 tests) | V-EXEC |
| R38 | Part 10 | Secrets excluded, never displayed | `settings.public_summary`, `.gitignore` | — | `/system/config` | `test_config_never_exposes_secrets` | V-EXEC |
| R39 | Part 13 | Windows and Docker execution | `start.bat`, `docker-compose.yml` | — | — | — | IMPL (not executed: no Windows or Docker in build environment) |
| R40 | Part 13 | Sample vs full mode visible | `RUN_MODE`, `mode_banner` | — | all pages | — | IMPL |
