# Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Dashboard: "API not reachable" | API not started | `uvicorn backend.main:app --port 8000`; for a remote API, set `API_BASE_URL` |
| 503 "PostgreSQL unreachable" | container down or wrong `PG_*` settings | `docker compose up -d postgres`; check `.env`; `docker compose logs postgres` |
| 503 "MongoDB unreachable" | auth mismatch | `MONGO_URI` must include `?authSource=admin` and the password from `MONGO_PASSWORD` |
| 503 "InfluxDB unreachable" / 401 | token or org mismatch | `INFLUX_TOKEN` and `INFLUX_ORG` must equal the compose init values; to re-initialize, run `docker compose down -v` (**destroys data**) |
| Neo4j auth failure | password changed after the first start | the password is set only on first start; reset with `docker compose down -v` or `neo4j-admin` |
| Discovery: `MISSING` for a source | file absent or content not recognized | Dataset Explorer → schema preview; check the column names against README §3 |
| `UNRECOGNIZED` source | unexpected schema | inspect the preview; extend `backend/discovery/classifier.py` if it is a legitimate variant |
| Shapefile "missing sidecar files" | `.shx`, `.dbf` or `.prj` not copied | copy the whole shapefile set together |
| "no CRS; refusing to guess" | missing `.prj` | supply the `.prj`; no CRS is ever assumed |
| Docker cannot see Windows data | drive not shared, or backslashes | `HOST_DATA_ROOT=C:/Users/you/...`; Docker Desktop → Settings → Resources → File sharing |
| All facilities "withheld" | too little evidence (e.g. no tracts, no gauge links, Neo4j down) | load the missing sources, or lower `min_evidence_completeness` in `config/scoring.yaml` **and report that you did** |
| No flood evidence in study area | NOAA events lack coordinates and SAR chips are outside Harris County | add user flood polygons (e.g. FEMA or local inundation maps) to DATA_ROOT |
| Benchmarks "NOT EXECUTED" | store down, or mirrors not prepared | start the store; run `python scripts/run_benchmarks.py --prepare` |
| Slow road ingestion | large shapefile in full mode | expected; for a quick check use `RUN_MODE=sample` |
| Logs | | `logs/ufi.log` (JSON lines, rotated at 10 MB); Dashboard → System Administration |
