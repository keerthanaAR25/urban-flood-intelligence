# Urban Flood Intelligence — Requirement-Driven Polyglot Data Architecture

Research prototype for **"Requirement-Driven Polyglot Data Architecture for Urban Flood Intelligence and
Critical-Infrastructure Impact Prioritization"** (Harris County, Texas study area).

> **Research prototype.** Outputs are evidence-based decision-support *indicators*. They are not official
> emergency instructions, and the system never dispatches resources or controls anything.

| Workload | Store | Module |
|---|---|---|
| Continuous gauge observations (USGS) | **InfluxDB 2.x** | `backend/database/influxdb`, `backend/ingestion/influx_ingest.py` |
| Flexible flood-event documents (NOAA Storm Events) | **MongoDB** | `backend/database/mongodb`, `backend/ingestion/mongo_ingest.py` |
| Roads, facilities, population, flood extents (structured + spatial hub) | **PostgreSQL + PostGIS** | `backend/database/postgres`, `backend/ingestion/postgres_ingest.py`, `backend/geospatial` |
| Flood → area → road → facility → population dependencies | **Neo4j** | `backend/database/neo4j`, `backend/graph` |
| Sentinel-1 flood-extent extraction (Sen1Floods11) | Python pipeline → PostGIS | `backend/satellite` |
| Cross-model integration | all four | `backend/integration/engine.py` |
| Impact analysis + priority ranking | all four | `backend/prioritization` |
| Benchmarks (incl. single-database alternatives) | all four | `backend/benchmarking` |

Read **`docs/verification/IMPLEMENTATION_VERIFICATION_REPORT.md`** first: it states exactly what was
executed and verified, and what was not.

---

## 1. Prerequisites

* Python 3.10–3.12
* Docker Desktop (for the four databases), with about 10 GB RAM available to Docker
* Your dataset folders (see §3)

## 2. Quick start (Windows)

```bat
cd urban-flood-intelligence
copy .env.example .env
notepad .env          REM set DATA_ROOT and every change_me_* password/token
start.bat
```

`start.bat` performs these steps:

1. Creates `.venv` and installs `requirements.txt`.
2. Starts the four databases with `docker compose up -d postgres mongodb influxdb neo4j`.
3. Runs dataset discovery and database initialization.
4. Opens the API (http://localhost:8000/docs) and the dashboard (http://localhost:8501).

Then run the pipeline from **Dashboard → System Administration → `full_pipeline`**, or step by step (§4).

### Fully containerized alternative

```bat
REM in .env: HOST_DATA_ROOT=C:/Users/<you>/Downloads/flood_data   (forward slashes)
docker compose up -d --build
```

Docker Desktop must be allowed to share the drive that holds `HOST_DATA_ROOT`. The folder is mounted
read-only at `/data`.

## 3. Datasets

Point `DATA_ROOT` at the folder that contains your dataset folders. Folder names do not matter, because
every file is classified by its **content**: column names, OSM tags, raster naming conventions and shapefile fields.

| Source | Expected content | Status hints |
|---|---|---|
| NOAA Storm Events | `StormEvents_details-ftp_v1.0_dYYYY_*.csv[.gz]` | Filtered to TEXAS / HARRIS at ingest (`config/datasets.yaml → noaa.scope`) |
| USGS | NWIS RDB, OGC Water Data CSV/JSON, or IV WaterML-JSON; optional time-series metadata | Station coordinates are taken only from metadata files |
| TIGER/Line roads | `tl_2025_48201_roads.*`, the full shapefile set | Harris County (FIPS 48201) |
| TIGER tracts *(recommended)* | `tl_2025_48_tract.*` | **Required** for sub-county population exposure |
| ACS B01003 | `ACSDT5Y2024.B01003-Data.csv` | A county-only file allows no sub-county exposure; download all Harris County **tracts** |
| OSM facilities | `hospital.geojson`, `shelter.geojson` | Original properties are preserved |
| Sen1Floods11 | `*_S1Hand.tif` **and** matching `*_LabelHand.tif` | Without labels, no metrics are produced. Chips outside Harris County are used for method validation only |
| User flood polygons *(optional)* | `.geojson` / `.shp` with "flood" in the name | Loaded as `user_supplied` evidence |

Run `python scripts/discover_datasets.py` and read `results/inventory/readiness.csv` before ingesting.

## 4. Step-by-step execution

```bat
.venv\Scripts\activate
python scripts\discover_datasets.py          REM 1. inventory + readiness + coverage + duplicates
python scripts\initialize_databases.py       REM 2. PostGIS schema, Mongo validator/indexes, Influx bucket, Neo4j constraints
python scripts\ingest_all.py                 REM 3. sources -> workload-specific stores
python scripts\run_satellite.py              REM 4. Sen1Floods11 extraction/evaluation -> PostGIS
python scripts\run_integration.py            REM 5. event sync, temporal alignment, spatial derivation, graph sync, reconciliation
python scripts\run_analysis.py --skip-spatial REM 6. priority ranking + sensitivity analysis
python scripts\run_benchmarks.py --prepare --reps 10 --warmup 2 --scales 0.1 0.25 0.5 1.0   REM 7. benchmarks
python scripts\run_benchmarks.py --workloads int_full_pipeline --reps 3 --integration     REM integration overhead
python scripts\export_results.py             REM 8. CSV / GeoJSON exports
python scripts\validate_system.py --with-tests REM 9. evidence-based verification report
uvicorn backend.main:app --port 8000         REM API
streamlit run frontend\dashboard.py          REM dashboard
```

All steps are **re-runnable**: canonical IDs are deterministic, writes are upserts or `MERGE`, and graph cleanup is
incremental.

**Run modes.** `RUN_MODE=sample` bounds the inputs: 5,000 roads, 20,000 NOAA rows, 50,000 observations and 8 SAR chips.
Use it for quick validation only. `RUN_MODE=full` processes everything and is the default. The dashboard shows which
mode produced the displayed results.

## 5. Tests

```bat
pytest                          REM unit + API tests always run; integration tests skip if a store is down
pytest -m integration           REM integration tests (use SEPARATE *_test databases, never your research data)
```

Dashboard smoke tests run when the API is reachable at `API_BASE_URL`.

## 6. Project layout

```
config/        settings.py (env), datasets.yaml, database.yaml, scoring.yaml, benchmarks.yaml
backend/       main.py (FastAPI), api/, core/, discovery/, ingestion/, database/{postgres,mongodb,influxdb,neo4j}/,
               integration/, geospatial/, satellite/, graph/, prioritization/, benchmarking/, monitoring/, services/, utils/
frontend/      dashboard.py (Executive Overview) + pages/02..12, components/
migrations/    postgres/001_initial_schema.sql
scripts/       CLI entry points (see §4)
tests/         unit/, api/, integration/, dashboard/, fixtures_factory.py (synthetic test-only fixtures)
docs/          architecture, database design, data dictionary, integration, methodology, benchmark protocol,
               limitations, troubleshooting, backup/restore, requirements traceability, verification/
results/       inventory/, quality/, models/, rankings/, benchmarks/, reports/, exports/  (generated)
```

## 7. Documentation index

* `docs/architecture.md`: the seven-stage architecture and its mapping to code
* `docs/database_design.md`: schemas, indexes, constraints and data models for all four stores
* `docs/data_dictionary.md`: tables, collections, measurements, graph labels and fields
* `docs/integration_strategy.md`: canonical IDs, matching rules, eventual consistency
* `docs/methodology.md`: exposure semantics, accessibility, population, scoring, satellite method
* `docs/benchmark_protocol.md`: workloads, comparability rules, statistics
* `docs/limitations.md`: what this prototype cannot claim
* `docs/troubleshooting.md` and `docs/backup_restore.md`
* `docs/requirements_traceability.md`: PPT requirement → code → test → status
* `docs/verification/`: verification report and raw test output
