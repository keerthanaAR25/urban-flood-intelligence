# Architecture

This implements PPT slides 21–22. The sequence is **Problem → Data → Workload → Requirement → Model**
(slide 13): each technology was chosen after its workload was identified.

```
Stage 1 SOURCES          Stage 2 STORES / PROCESSING        Stage 3 INTEGRATION        Stage 4 GRAPH   Stage 5-7
USGS (RDB/OGC/IV) ─────► InfluxDB  water_observation ──┐
NOAA Storm Events ─────► MongoDB   storm_events ───────┤   canonical IDs             Neo4j            Impact analysis
Sen1Floods11 S1/Label ─► satellite pipeline ──► PostGIS├─► spatial matching ───────► FloodArea…       → Priority ranking
TIGER roads/tracts ────► PostGIS   core.roads/boundaries   temporal alignment          Road…           → Dashboard
ACS B01003 ────────────► PostGIS   core.population_*   │   derived relationships       Facility…          (decision support,
OSM hospitals/shelters ► PostGIS   core.facilities ────┘   reconciliation              PopulationArea      no autonomous control)
```

## Roles

* **PostgreSQL + PostGIS is the integration hub** (slide 21). It holds the canonical-entity registry
  (`integ.canonical_entities`), provenance (`integ.source_files`), run, error and reconciliation bookkeeping,
  every derived spatial relationship (`analytics.*`) and the ranking audit trail.
* **MongoDB** stays the system of record for event documents. Only event locations and times are mirrored to
  `integ.event_locations`, which is needed for spatial joins.
* **InfluxDB** stays the system of record for observations. Temporal alignment queries it directly with Flux
  and stores only derived peak/percentile links.
* **Neo4j** receives nodes and relationships derived from the hub evidence. It answers multi-hop dependency
  queries.

## Code map per stage

| Stage | Code |
|---|---|
| 1 Discovery | `backend/discovery/{inventory,inspectors,classifier}.py` |
| 2 Ingestion | `backend/ingestion/*`, `backend/satellite/sen1floods11.py` |
| 3 Integration | `backend/integration/engine.py` (orchestrator), `backend/geospatial/spatial_analysis.py` |
| 4 Graph | `backend/graph/{builder,queries}.py` |
| 5 Impact | `backend/geospatial/spatial_analysis.py`, `backend/api/routes_analysis.py` (`/impact-analysis`) |
| 6 Priority | `backend/prioritization/{scoring,engine}.py` |
| 7 Decision support | `backend/main.py` + `backend/api/*` (FastAPI), `frontend/*` (Streamlit, 12 pages) |
| Evaluation (O7) | `backend/benchmarking/{workloads,runner}.py` |

## Runtime

* The FastAPI app runs long jobs in a background thread pool. Each job is recorded in `results/jobs.sqlite`,
  which is deliberately independent of the four research databases.
* The dashboard calls only the API. Every number it displays comes from an API response.
* Each database has its own connection module and health check. When one store is down, only the features
  that depend on it fail, and they return HTTP 503 with remediation text.
